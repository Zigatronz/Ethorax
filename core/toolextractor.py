from __future__ import annotations
import json
import re
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import QObject, QThread, Signal
from core.logger import logger
from core.tool_registry import tool_registry


def is_ui_bound_tool(tool_name: str) -> bool:
    # Delegates UI-thread binding detection to declarative tool registry metadata
    return tool_registry.is_ui_bound_tool(tool_name)


class _UIBoundToolsView:
    # Backward-compatible membership view delegating `name in UI_BOUND_TOOLS` to ToolRegistry
    def __contains__(self, item: object) -> bool:
        return isinstance(item, str) and tool_registry.is_ui_bound_tool(item)


# Backward-compatible export for legacy callers checking `tool_name in UI_BOUND_TOOLS`
UI_BOUND_TOOLS: _UIBoundToolsView = _UIBoundToolsView()


def get_core_tool_schemas() -> List[Dict[str, Any]]:
    # Returns available core tool schemas from the unified tool registry
    return tool_registry.get_core_tool_schemas()


def _extract_semantic_keyword_tools(prompt: str, tool_summaries: List[Dict[str, str]]) -> List[str]:
    # Matches candidate tools dynamically using manifest-declared keywords and descriptions
    return tool_registry.match_keyword_tools(prompt=prompt, tool_summaries=tool_summaries)


class SLMFilterWorker(QThread):
    # Emits (prompt_snapshot, selected_tool_names_list)
    filter_completed: Signal = Signal(str, list)
    # Emits error string on network failure or abort
    filter_failed: Signal = Signal(str)

    def __init__(
        self,
        prompt: str,
        tool_summaries: List[Dict[str, str]],
        host: str,
        port: int,
        model_name: str,
        keep_alive: str = "10m",
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.prompt: str = prompt
        self.tool_summaries: List[Dict[str, str]] = tool_summaries
        self.host: str = host
        self.port: int = port
        self.model_name: str = model_name
        self.keep_alive: str = keep_alive
        self._is_aborted: bool = False

    def abort(self) -> None:
        # Marks worker as cancelled when user keeps typing
        self._is_aborted = True

    def run(self) -> None:
        # Combines manifest-driven keyword matching with fast local SLM tool filtering
        if not self.prompt.strip() or not self.tool_summaries:
            self.filter_completed.emit(self.prompt, [])
            return

        keyword_matches: List[str] = tool_registry.match_keyword_tools(
            prompt=self.prompt,
            tool_summaries=self.tool_summaries,
        )

        # If no dedicated Tool Filter model is configured, rely cleanly on metadata keyword matches
        if not str(self.model_name or "").strip():
            self.filter_completed.emit(self.prompt, keyword_matches)
            return

        endpoint: str = f"http://{self.host}:{self.port}/api/generate"
        tools_list_str: str = "\n".join(
            f"- {t['name']}: {t['description']}" for t in self.tool_summaries
        )

        slm_prompt: str = (
            "You are a fast tool selector for a desktop AI assistant.\n"
            "Given the user's current input, return ONLY a JSON array of tool names that might be useful.\n"
            "Rules:\n"
            "1. For personal or self-referential user questions (e.g. 'what is my name?', 'where do I live?', 'what do I like?', 'remember...'), "
            "select 'search_memory' (or 'save_memory'/'update_memory') and do NOT select 'web_search'.\n"
            "2. For requests asking to pull, find, show, or fetch images/photos/wallpapers from the web, select 'search_web_images'.\n"
            "3. For attached images or PDFs, select 'analyze_image' or 'read_pdf'.\n"
            "4. If no tools are needed, return [].\n"
            "5. Respond strictly with a JSON list of strings and nothing else.\n\n"
            f"Available Tools:\n{tools_list_str}\n\n"
            f"User Input: \"{self.prompt}\"\n\n"
            "Selected Tools JSON:"
        )

        payload: Dict[str, Any] = {
            "model": self.model_name,
            "prompt": slm_prompt,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": 0.0,
                "num_predict": 128,
            },
        }

        start_time: float = time.time()
        logger.debug(f"Running speculative SLM tool filter ({self.model_name}) for prompt: '{self.prompt[:60]}'")

        try:
            raw_data: bytes = json.dumps(payload).encode("utf-8")
            req: urllib.request.Request = urllib.request.Request(
                endpoint,
                data=raw_data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=12.0) as response:
                if self._is_aborted:
                    logger.debug("SLM filter request aborted after HTTP response")
                    return
                resp_json: Dict[str, Any] = json.loads(response.read().decode("utf-8"))
                raw_text: str = str(resp_json.get("response", "")).strip()

            valid_names: set[str] = {t["name"] for t in self.tool_summaries}
            selected: List[str] = self._parse_tool_list(raw_text, valid_names)

            # Merge deterministic metadata keyword matches with SLM picks
            merged: List[str] = list(selected)
            for kw_tool in keyword_matches:
                if kw_tool in valid_names and kw_tool not in merged:
                    merged.append(kw_tool)

            elapsed_ms: float = (time.time() - start_time) * 1000.0
            logger.debug(
                f"SLM Filter completed in {elapsed_ms:.1f}ms -> SLM={selected} | Keyword={keyword_matches} | Final={merged}"
            )
            if not self._is_aborted:
                self.filter_completed.emit(self.prompt, merged)

        except Exception as exc:
            if not self._is_aborted:
                logger.warning(f"SLM filter error ({self.model_name}): {exc}; falling back to keyword matches.")
                if keyword_matches:
                    self.filter_completed.emit(self.prompt, keyword_matches)
                else:
                    self.filter_failed.emit(str(exc))

    def _parse_tool_list(self, raw_text: str, valid_names: set[str]) -> List[str]:
        # Extracts JSON list of valid tool names from potentially markdown-wrapped SLM output
        cleaned: str = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
        match = re.search(r"\[[\s\S]*?\]", cleaned)
        candidate: str = match.group(0) if match else cleaned
        try:
            parsed: Any = json.loads(candidate)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip() in valid_names]
        except Exception as exc:
            logger.debug(f"SLM tool JSON parse fallback triggered: {exc}")
        return [name for name in valid_names if re.search(rf"\b{re.escape(name)}\b", cleaned)]


class ToolExtractor:
    # Thin backward-compatible facade delegating all tool queries and execution to ToolRegistry
    def get_all_tool_schemas(self) -> List[Dict[str, Any]]:
        return tool_registry.get_all_tool_schemas()

    def get_tool_summaries(self) -> List[Dict[str, str]]:
        return tool_registry.get_tool_summaries()

    def filter_schemas_by_names(self, tool_names: List[str]) -> List[Dict[str, Any]]:
        return tool_registry.filter_schemas_by_names(tool_names)

    def execute_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        return tool_registry.execute(tool_name=tool_name, arguments=arguments, context=context)


# Global singleton tool extractor instance
tool_extractor: ToolExtractor = ToolExtractor()
