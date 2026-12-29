from __future__ import annotations
import json
import re
import threading
import urllib.request
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional
from PySide6.QtCore import (
    QCoreApplication,
    QObject,
    QRunnable,
    QThread,
    Qt,
    Signal,
)
from core.logger import logger
from core.settings import get_configured_slm_model, get_ollama_base_url

if TYPE_CHECKING:
    from core.task.engine import TaskEngine


class _TaskMainThreadDispatcher(QObject):
    dispatch_requested: Signal = Signal(object)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.dispatch_requested.connect(self._on_dispatch, Qt.ConnectionType.QueuedConnection)

    def _on_dispatch(self, fn: Any) -> None:
        if callable(fn):
            try:
                fn()
            except Exception as exc:
                logger.error(f"[TaskEngine] Main-thread dispatch error: {exc}", exc_info=True)


_TASK_MAIN_DISPATCHER: Optional[_TaskMainThreadDispatcher] = None
_TASK_DISPATCHER_LOCK: threading.Lock = threading.Lock()


def _run_on_main_thread(fn: Any) -> None:
    # Safely executes a callable on the Qt main GUI thread from any QThreadPool / background thread
    global _TASK_MAIN_DISPATCHER
    app = QCoreApplication.instance()
    if app is None or QThread.currentThread() == app.thread():
        fn()
        return
    with _TASK_DISPATCHER_LOCK:
        if _TASK_MAIN_DISPATCHER is None:
            _TASK_MAIN_DISPATCHER = _TaskMainThreadDispatcher()
        if _TASK_MAIN_DISPATCHER.thread() != app.thread():
            _TASK_MAIN_DISPATCHER.moveToThread(app.thread())
        dispatcher = _TASK_MAIN_DISPATCHER
    dispatcher.dispatch_requested.emit(fn)


def _execute_tool_safely(tool_name: str, tool_args: Dict[str, Any]) -> Any:
    # Executes internal task hooks or registered Ethorax core/extension tools safely
    clean_name: str = str(tool_name or "").strip()
    if clean_name == "optimize_memories":
        from core.memory import memory_engine

        return memory_engine.optimize_memories()

    from core.toolextractor import is_ui_bound_tool, tool_extractor

    app = QCoreApplication.instance()
    if (
        is_ui_bound_tool(clean_name)
        and app is not None
        and QThread.currentThread() != app.thread()
    ):
        # Marshal UI-bound core & extension tools onto the Qt main thread via QueuedConnection
        done_evt = threading.Event()
        box: Dict[str, Any] = {"result": None, "error": None}

        def _invoke_ui() -> None:
            try:
                box["result"] = tool_extractor.execute_tool(clean_name, tool_args)
            except Exception as exc:
                box["error"] = str(exc)
            finally:
                done_evt.set()

        _run_on_main_thread(_invoke_ui)
        if not done_evt.wait(timeout=30.0):
            return {"status": "error", "message": f"UI tool '{clean_name}' timed out."}
        if box["error"] is not None:
            return {"status": "error", "message": str(box["error"])}
        res_ui: Any = box["result"]
        if isinstance(res_ui, tuple) and len(res_ui) == 2 and isinstance(res_ui[0], dict) and isinstance(res_ui[1], bool):
            return res_ui[0]
        return res_ui

    res_direct: Any = tool_extractor.execute_tool(clean_name, tool_args)
    if isinstance(res_direct, tuple) and len(res_direct) == 2 and isinstance(res_direct[0], dict) and isinstance(res_direct[1], bool):
        return res_direct[0]
    return res_direct


def _run_slm_agentic_process(
    slm_prompt: str,
    allowed_tools: List[str],
    max_rounds: int = 4,
    event_ctx: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    # Runs a restricted mini-ReAct SLM agent loop using only allowed_tools via core/toolextractor.py
    slm_model: str = get_configured_slm_model()
    if not slm_model:
        return {"status": "error", "message": "No SLM model configured for agentic task execution."}

    from core.toolextractor import tool_extractor

    all_tools: List[Dict[str, Any]] = tool_extractor.get_all_tool_schemas()
    allowed_set = set(allowed_tools)
    filtered_tools: List[Dict[str, Any]] = [
        t
        for t in all_tools
        if str(t.get("function", {}).get("name", "")) in allowed_set
    ]

    today_str: str = datetime.now().strftime("%A, %d/%m/%Y")
    context_text: str = json.dumps(event_ctx or {}, ensure_ascii=False, default=str)
    messages: List[Dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                f"You are Ethorax's Autonomous Task Agent. Current date: {today_str}. "
                "Execute the assigned automation objective concisely using only the provided tools. "
                "When event context is supplied, use it as factual input. "
                "It describes the event that triggered this task. "
                "Common fields: task_id, task_name, event_type. "
                "For process_started events, process may contain: pid, create_time, "
                "name, exe, folder, username. "
                "For folder_watch events, available file fields include: file_path, "
                "filepath, path, file_name, filename, file_stem, file_ext, ext, "
                "watch_dir, folder. "
                "Use the exact keys and values present in the Event context JSON. "
                "Some fields may be absent depending on the event type. "
                "Do not invent missing values or assume unavailable fields exist."
            ),
        },
        {
            "role": "user",
            "content": (
                f"[{datetime.now().strftime('%d/%m/%Y %H:%M')}] {slm_prompt}\n\n"
                f"Event context (JSON): {context_text}"
            ),
        },
    ]

    base_url: str = get_ollama_base_url()
    executed_steps: List[Dict[str, Any]] = []
    final_text: str = ""

    for _round_idx in range(max_rounds):
        payload: Dict[str, Any] = {
            "model": slm_model,
            "messages": messages,
            "stream": False,
            "keep_alive": "10m",
            "options": {"temperature": 0.2, "num_ctx": 4096},
        }
        if filtered_tools:
            payload["tools"] = filtered_tools

        req = urllib.request.Request(
            f"{base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))

        msg: Dict[str, Any] = raw.get("message", {}) or {}
        content: str = re.sub(
            r"<think>.*?</think>",
            "",
            str(msg.get("content", "")),
            flags=re.DOTALL,
        ).strip()
        tool_calls: List[Dict[str, Any]] = list(msg.get("tool_calls") or [])

        if not tool_calls:
            final_text = content
            break

        messages.append(
            {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }
        )

        for tc in tool_calls:
            fn: Dict[str, Any] = tc.get("function", {}) or {}
            t_name: str = str(fn.get("name", "")).strip()
            t_args: Any = fn.get("arguments", {})
            if isinstance(t_args, str):
                try:
                    t_args = json.loads(t_args)
                except Exception:
                    t_args = {}
            if not isinstance(t_args, dict):
                t_args = {}

            if t_name not in allowed_set:
                t_res: Any = {
                    "status": "error",
                    "message": f"Tool '{t_name}' is not in this task's allowed_tools list.",
                }
            else:
                t_res = _execute_tool_safely(t_name, t_args)

            executed_steps.append(
                {
                    "tool_name": t_name,
                    "tool_args": t_args,
                    "result": t_res,
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "name": t_name,
                    "content": json.dumps(t_res, ensure_ascii=False, default=str)[:3000],
                }
            )

    return {
        "status": "success",
        "mode": "slm",
        "model": slm_model,
        "steps": executed_steps,
        "response": final_text,
    }


class _TaskExecutionRunnable(QRunnable):
    # Executes guard condition evaluation and/or process actions inside QThreadPool
    def __init__(
        self,
        engine: "TaskEngine",
        task_id: str,
        bypass_condition: bool = False,
        event_ctx: Optional[Dict[str, Any]] = None,
        process_event: bool = False,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._task_id = task_id
        self._bypass_condition = bypass_condition
        self._event_ctx = dict(event_ctx or {})
        self._process_event = process_event

    def run(self) -> None:
        self._engine._run_task_worker(
            self._task_id,
            bypass_condition=self._bypass_condition,
            event_ctx=self._event_ctx,
            process_event=self._process_event,
        )


class _FileWatchTaskRunnable(QRunnable):
    """Execute one File Watch event outside the GUI thread."""

    def __init__(
        self,
        engine: "TaskEngine",
        task_id: str,
        event_type: str,
        bypass_condition: bool = False,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._task_id = task_id
        self._event_type = event_type
        self._bypass_condition = bypass_condition

    def run(self) -> None:
        self._engine._run_file_watch_task_worker(
            self._task_id,
            self._event_type,
            bypass_condition=self._bypass_condition,
        )


class _WatchTaskRunnable(QRunnable):
    # Evaluates debounced OS folder watch events and runs matching actions off the GUI thread
    def __init__(
        self,
        engine: "TaskEngine",
        task_id: str,
        force_existing: bool = False,
        bypass_condition: bool = False,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._task_id = task_id
        self._force_existing = force_existing
        self._bypass_condition = bypass_condition

    def run(self) -> None:
        self._engine._run_watch_task_worker(
            self._task_id,
            force_existing=self._force_existing,
            bypass_condition=self._bypass_condition,
        )
