from __future__ import annotations
import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QObject, QThread, Signal

from core.llm.thinking_engine import (
    compress_search_snippets_bullets,
    extract_think_blocks,
    parse_json_dict,
    parse_json_list,
    strip_think_tags,
)
from core.logger import logger
from core.searxng import searxng_manager
from core.ui.settings.config_store import get_configured_main_model, load_settings
from core.workspace.patcher import apply_exact_context_patch, parse_search_replace_blocks
from core.workspace.scanner import (
    extract_raw_slice_without_line_numbers,
    generate_workspace_tree,
)
from core.workspace.verifier import verify_workspace_file


def _slugify_module_name(rel_path: str) -> str:
    # Converts a relative module path into a safe file-stem slug for task_XX_<module>.md
    stem: str = Path(str(rel_path or "module")).stem
    cleaned: str = re.sub(r"[^a-zA-Z0-9_-]+", "_", stem).strip("_").lower()
    return (cleaned[:32] or "module")


class WorkspaceAgentWorker(QThread):
    # Non-blocking Automated SDLC RAD Execution Engine using compact single-module loops in .local_agent/
    status_updated: Signal = Signal(str)
    step_logged: Signal = Signal(str, str)
    thinking_extracted: Signal = Signal(str)
    token_usage_updated: Signal = Signal(int, int, int)
    workspace_completed: Signal = Signal(str, str, dict)
    request_failed: Signal = Signal(str)

    def __init__(
        self,
        workspace_dir: str,
        requirement_prompt: str,
        custom_verify_cmd: str = "",
        max_retries: Optional[int] = None,
        max_searxng_queries: Optional[int] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        model_name: Optional[str] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        settings: Dict[str, Any] = load_settings()
        self.workspace_dir: Path = Path(str(workspace_dir or ".")).resolve()
        self.state_dir: Path = self.workspace_dir / ".local_agent"
        self.requirement_prompt: str = str(requirement_prompt or "").strip()
        self.custom_verify_cmd: str = str(custom_verify_cmd or "").strip()
        self.max_retries: int = max(
            1,
            min(6, int(max_retries if max_retries is not None else settings.get("workspace_max_retries", 3) or 3)),
        )
        self.max_searxng_queries: int = max(
            0,
            min(2, int(max_searxng_queries if max_searxng_queries is not None else settings.get("workspace_max_searxng_queries", 2) or 2)),
        )
        self.num_ctx: int = max(2048, min(6144, int(settings.get("thinking_num_ctx", 4096) or 4096)))
        self.host: str = str(host or settings.get("ollama_host", "127.0.0.1")).strip() or "127.0.0.1"
        self.port: int = int(port or settings.get("ollama_port", 11434) or 11434)
        self.model_name: str = str(model_name or get_configured_main_model(settings)).strip()
        self._is_aborted: bool = False
        self._active_stream: Any = None

    def abort(self) -> None:
        # Cancels ongoing Ollama calls and stops subsequent SDLC iterations immediately
        self._is_aborted = True
        stream_ref: Any = self._active_stream
        self._active_stream = None
        if stream_ref is not None:
            try:
                stream_ref.close()
            except Exception:
                stream_ref = None

    def _emit_status(self, msg: str) -> None:
        if not self._is_aborted:
            self.status_updated.emit(msg)

    def _log_step(self, title: str, detail: str = "") -> None:
        if not self._is_aborted:
            self.step_logged.emit(title, detail)

    def _call_ollama(
        self,
        system_prompt: str,
        user_prompt: str,
        think: bool = False,
        temperature: float = 0.15,
        timeout: float = 180.0,
    ) -> str:
        # Streams compact Ollama /api/chat payload via requests (with urllib fallback) and strips <think> tags cleanly
        if self._is_aborted:
            raise RuntimeError("Workspace workflow aborted by user.")

        endpoint: str = f"http://{self.host}:{self.port}/api/chat"
        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": True,
            "think": bool(think),
            "keep_alive": "10m",
            "options": {
                "temperature": temperature,
                "num_ctx": self.num_ctx,
            },
        }

        def _post_stream(req_payload: Dict[str, Any]) -> Tuple[str, str, int, int]:
            chunks: List[str] = []
            think_parts: List[str] = []
            prompt_eval: int = 0
            eval_cnt: int = 0
            try:
                import requests

                with requests.post(endpoint, json=req_payload, stream=True, timeout=timeout) as resp:
                    self._active_stream = resp
                    try:
                        if resp.status_code == 400 and "think" in req_payload:
                            retry_p = dict(req_payload)
                            retry_p.pop("think", None)
                            return _post_stream(retry_p)
                        resp.raise_for_status()
                        for line in resp.iter_lines(decode_unicode=True):
                            if self._is_aborted:
                                break
                            if not line:
                                continue
                            try:
                                chunk_obj: Dict[str, Any] = dict(json.loads(line))
                            except Exception:
                                continue
                            msg_p: Dict[str, Any] = dict(chunk_obj.get("message") or {})
                            if msg_p.get("content"):
                                chunks.append(str(msg_p["content"]))
                            if msg_p.get("thinking"):
                                think_parts.append(str(msg_p["thinking"]))
                            if chunk_obj.get("done"):
                                prompt_eval = int(chunk_obj.get("prompt_eval_count", 0) or 0)
                                eval_cnt = int(chunk_obj.get("eval_count", 0) or 0)
                                break
                    finally:
                        self._active_stream = None
                return "".join(chunks), "".join(think_parts), prompt_eval, eval_cnt
            except ImportError:
                raw_bytes: bytes = json.dumps(req_payload).encode("utf-8")
                req = urllib.request.Request(
                    endpoint,
                    data=raw_bytes,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        self._active_stream = resp
                        try:
                            while not self._is_aborted:
                                raw_ln = resp.readline()
                                if not raw_ln:
                                    break
                                line_s: str = raw_ln.decode("utf-8", errors="replace").strip()
                                if not line_s:
                                    continue
                                try:
                                    chunk_obj = dict(json.loads(line_s))
                                except Exception:
                                    continue
                                msg_p = dict(chunk_obj.get("message") or {})
                                if msg_p.get("content"):
                                    chunks.append(str(msg_p["content"]))
                                if msg_p.get("thinking"):
                                    think_parts.append(str(msg_p["thinking"]))
                                if chunk_obj.get("done"):
                                    prompt_eval = int(chunk_obj.get("prompt_eval_count", 0) or 0)
                                    eval_cnt = int(chunk_obj.get("eval_count", 0) or 0)
                                    break
                        finally:
                            self._active_stream = None
                except urllib.error.HTTPError as http_err:
                    if http_err.code == 400 and "think" in req_payload:
                        retry_p = dict(req_payload)
                        retry_p.pop("think", None)
                        return _post_stream(retry_p)
                    raise
                return "".join(chunks), "".join(think_parts), prompt_eval, eval_cnt

        raw_out, native_think, p_tok, e_tok = _post_stream(payload)
        if p_tok > 0 and not self._is_aborted:
            self.token_usage_updated.emit(p_tok, e_tok, self.num_ctx)

        tag_think: str = extract_think_blocks(raw_out)
        combined_think: str = "\n\n".join(t for t in (native_think.strip(), tag_think) if t).strip()
        if combined_think and not self._is_aborted:
            self.thinking_extracted.emit(combined_think)

        return strip_think_tags(raw_out)

    def _step1_generate_tree(self) -> Tuple[str, List[Dict[str, Any]]]:
        self._emit_status("Workspace Step 1/6 · Scanning workspace tree...")
        tree_text, entries = generate_workspace_tree(self.workspace_dir)
        self._log_step(
            "🌳 Step 1 · Workspace Tree (.local_agent/tree.txt)",
            f"Scanned {len(entries)} file(s).\n\n{tree_text[:1800]}",
        )
        return tree_text, entries

    def _step2_master_plan(self, tree_text: str) -> str:
        self._emit_status("Workspace Step 2/6 · Generating master_plan.md...")
        compact_tree: str = tree_text[:4500]
        sys_prompt: str = (
            "You are a senior software architect creating a concise, low-VRAM master plan.\n"
            "Output structured Markdown containing:\n"
            "1. ## Goal Summary\n"
            "2. ## Affected Modules (exact relative file paths)\n"
            "3. ## Shared Interface / Contract Rules (exact function signatures, data schemas, imports, and invariants that MUST NOT break)."
        )
        user_prompt: str = (
            f"User Requirement:\n{self.requirement_prompt}\n\n"
            f"Workspace File Tree (tree.txt):\n{compact_tree}\n\n"
            "Write master_plan.md concisely (max ~600 words):"
        )
        master_plan_md: str = self._call_ollama(sys_prompt, user_prompt, think=True, temperature=0.15)
        (self.state_dir / "master_plan.md").write_text(master_plan_md, encoding="utf-8")
        self._log_step("📐 Step 2 · Master Plan (.local_agent/master_plan.md)", master_plan_md)
        return master_plan_md

    def _step3_breakdown_tasks(
        self,
        master_plan_md: str,
        tree_entries: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        self._emit_status("Workspace Step 3/6 · Creating atomic single-module task specs...")
        valid_paths: Set[str] = {str(e["path"]) for e in tree_entries}
        breakdown_sys: str = (
            "Break master_plan.md into sequential single-module tasks.\n"
            "Return ONLY a JSON array (max 6 tasks) where each object has exact keys:\n"
            '{"target_file": "relative/path.py", "problem_statement": "...", '
            '"acceptance_criteria": "...", "interface_contract": "...", "symbols": ["func_or_class_name"]}.'
        )
        breakdown_user: str = (
            f"Requirement:\n{self.requirement_prompt}\n\n"
            f"master_plan.md:\n{master_plan_md[:3200]}\n\n"
            "Output strict JSON array only:"
        )
        raw_json: str = self._call_ollama(breakdown_sys, breakdown_user, think=False, temperature=0.1)
        cleaned: str = strip_think_tags(raw_json)
        fence_m = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
        cand: str = fence_m.group(1).strip() if fence_m is not None else cleaned
        arr_m = re.search(r"\[[\s\S]*\]", cand)

        parsed_items: List[Dict[str, Any]] = []
        if arr_m is not None:
            try:
                decoded: Any = json.loads(arr_m.group(0))
                if isinstance(decoded, list):
                    for item in decoded:
                        if isinstance(item, dict) and str(item.get("target_file", "")).strip():
                            parsed_items.append(dict(item))
            except Exception as exc:
                logger.debug(f"[Workspace] Breakdown JSON parse fallback: {exc}")

        if not parsed_items:
            fallback_path: str = next(iter(sorted(valid_paths)), "main.py")
            parsed_items = [
                {
                    "target_file": fallback_path,
                    "problem_statement": self.requirement_prompt,
                    "acceptance_criteria": "Satisfy user requirement while passing syntax verification.",
                    "interface_contract": "Preserve existing public signatures.",
                    "symbols": [],
                }
            ]

        tasks: List[Dict[str, Any]] = []
        for idx, item in enumerate(parsed_items[:6], start=1):
            rel_path: str = str(item.get("target_file", "")).strip().lstrip("/\\").replace("\\", "/")
            symbols: List[str] = [str(s).strip() for s in list(item.get("symbols", []) or []) if str(s).strip()]
            slug: str = _slugify_module_name(rel_path)
            task_filename: str = f"task_{idx:02d}_{slug}.md"
            result_filename: str = f"result_{idx:02d}_{slug}.md"
            code_slice: str = extract_raw_slice_without_line_numbers(
                self.workspace_dir,
                rel_path,
                symbol_hints=symbols,
                max_lines=125,
            )
            task_md: str = self._format_task_spec_markdown(
                idx=idx,
                rel_path=rel_path,
                problem=str(item.get("problem_statement", "")).strip(),
                criteria=str(item.get("acceptance_criteria", "")).strip(),
                contract=str(item.get("interface_contract", "")).strip(),
                code_slice=code_slice,
                extra_guidance="",
            )
            (self.state_dir / task_filename).write_text(task_md, encoding="utf-8")
            tasks.append(
                {
                    "index": idx,
                    "slug": slug,
                    "target_file": rel_path,
                    "problem_statement": str(item.get("problem_statement", "")).strip(),
                    "acceptance_criteria": str(item.get("acceptance_criteria", "")).strip(),
                    "interface_contract": str(item.get("interface_contract", "")).strip(),
                    "symbols": symbols,
                    "task_file": task_filename,
                    "result_file": result_filename,
                    "task_md": task_md,
                }
            )

        self._log_step(
            f"📦 Step 3 · Atomic Tasks ({len(tasks)} modules)",
            "\n".join(f"- {t['task_file']} -> `{t['target_file']}`" for t in tasks),
        )
        return tasks

    @staticmethod
    def _format_task_spec_markdown(
        idx: int,
        rel_path: str,
        problem: str,
        criteria: str,
        contract: str,
        code_slice: str,
        extra_guidance: str = "",
    ) -> str:
        sections: List[str] = [
            f"# Task {idx:02d}: `{rel_path}`",
            "",
            "## Target File Path",
            f"`{rel_path}`",
            "",
            "## Problem Statement & Acceptance Criteria",
            f"- **Problem:** {problem or 'Implement required module update.'}",
            f"- **Acceptance Criteria:** {criteria or 'Pass verification cleanly.'}",
            "",
            "## Interface Contract",
            contract or "Preserve existing public exports and cross-module signatures.",
            "",
            "## Relevant Code Slice",
            "```",
            code_slice,
            "```",
        ]
        if extra_guidance.strip():
            sections.extend(["", "## Error Recovery Context", extra_guidance.strip()])
        return "\n".join(sections).strip() + "\n"

    def _step4_execute_single_task(self, task: Dict[str, Any]) -> Dict[str, Any]:
        idx: int = int(task["index"])
        rel_path: str = str(task["target_file"])
        target_abs: Path = (self.workspace_dir / rel_path).resolve()

        # Refresh targeted slice right before executing in case earlier cycle modified something
        fresh_slice: str = extract_raw_slice_without_line_numbers(
            self.workspace_dir,
            rel_path,
            symbol_hints=list(task.get("symbols") or []),
            max_lines=125,
        )
        task_md: str = self._format_task_spec_markdown(
            idx=idx,
            rel_path=rel_path,
            problem=str(task.get("problem_statement", "")),
            criteria=str(task.get("acceptance_criteria", "")),
            contract=str(task.get("interface_contract", "")),
            code_slice=fresh_slice,
            extra_guidance=str(task.get("extra_guidance", "")),
        )
        (self.state_dir / str(task["task_file"])).write_text(task_md, encoding="utf-8")

        self._emit_status(f"Workspace Step 4 · Patching `{rel_path}` ({task['task_file']})...")
        patch_sys: str = (
            "You are a surgical code editor running in strict low-VRAM mode.\n"
            "NEVER rewrite an entire file. Output ONLY exact-context search/replace patch block(s) in this exact format:\n"
            "<<<<<<< SEARCH\n"
            "<exact verbatim lines copied from Relevant Code Slice>\n"
            "=======\n"
            "<replacement lines>\n"
            ">>>>>>> REPLACE\n\n"
            "Rules:\n"
            "- If creating a brand-new file that does not exist yet, leave SEARCH empty between <<<<<<< SEARCH and =======.\n"
            "- Every SEARCH block for an existing file MUST match uniquely (count == 1) verbatim, including indentation.\n"
            "- Respect the Interface Contract strictly."
        )
        patch_user: str = f"Execute this single-module task:\n\n{task_md[:3800]}"
        llm_patch_out: str = self._call_ollama(patch_sys, patch_user, think=True, temperature=0.1)
        blocks: List[Tuple[str, str]] = parse_search_replace_blocks(llm_patch_out)
        patch_res: Dict[str, Any] = apply_exact_context_patch(
            target_file=target_abs,
            blocks=blocks,
            workspace_dir=self.workspace_dir,
        )

        status_str: str = str(patch_res.get("status", "FAILED"))
        changes_str: str = str(patch_res.get("changes", "")).strip() or "None"
        err_summary: str = str(patch_res.get("error", "")).strip()
        verify_out: str = "Not run (patch failed)."

        if status_str == "SUCCESS":
            verify_res: Dict[str, Any] = verify_workspace_file(
                target_file=target_abs,
                workspace_dir=self.workspace_dir,
                custom_command=self.custom_verify_cmd,
            )
            verify_out = f"[{verify_res['command']}] {verify_res['output']}"
            if not verify_res.get("ok"):
                status_str = "FAILED"
                err_summary = f"Post-edit verification failed: {verify_res['output']}"

        result_md: str = "\n".join(
            [
                f"# Result {idx:02d}: `{rel_path}`",
                "",
                f"STATUS: {status_str}",
                f"CHANGES APPLIED: {changes_str}",
                f"VERIFICATION OUTPUT: {verify_out}",
                f"ERROR SUMMARY: {err_summary or 'None'}",
            ]
        ).strip() + "\n"
        (self.state_dir / str(task["result_file"])).write_text(result_md, encoding="utf-8")

        self._log_step(
            f"{'✅' if status_str == 'SUCCESS' else '❌'} Step 4 · {rel_path}",
            result_md,
        )
        return {
            "index": idx,
            "target_file": rel_path,
            "status": status_str,
            "changes": changes_str,
            "verification": verify_out,
            "error": err_summary,
            "result_md": result_md,
        }

    def _step5_audit_and_recover(
        self,
        tasks: List[Dict[str, Any]],
        results: List[Dict[str, Any]],
    ) -> Tuple[bool, List[Dict[str, Any]], str]:
        # Feeds compact result_XX_*.md summaries to audit completion and recover failing modules
        self._emit_status("Workspace Step 5 · Auditing module execution results...")
        combined_results: str = "\n\n".join(str(r.get("result_md", "")) for r in results)
        failed_results: List[Dict[str, Any]] = [r for r in results if r.get("status") != "SUCCESS"]

        audit_sys: str = (
            "Audit these module execution results against the requirement.\n"
            'Return ONLY JSON: {"all_passed": boolean, "summary": string, "searxng_queries": [string]}.\n'
            f"Only include up to {self.max_searxng_queries} concise technical search queries if a module failed due to an API/syntax/traceback error."
        )
        audit_user: str = (
            f"Requirement: {self.requirement_prompt[:400]}\n\n"
            f"Module Results:\n{combined_results[:3400]}"
        )
        audit_raw: str = self._call_ollama(audit_sys, audit_user, think=False, temperature=0.1)
        audit_obj: Dict[str, Any] = parse_json_dict(audit_raw)
        audit_summary: str = str(audit_obj.get("summary", "")).strip()

        if not failed_results and bool(audit_obj.get("all_passed", True)):
            return True, [], (audit_summary or "All modules passed patching and verification.")

        if not failed_results:
            return True, [], (audit_summary or "All modules passed deterministic verification.")

        # Recovery context via up to 2 SearXNG queries when enabled and available
        searxng_context: str = ""
        if self.max_searxng_queries > 0 and searxng_manager.is_available():
            raw_queries: Any = audit_obj.get("searxng_queries", [])
            queries: List[str] = (
                [str(q).strip() for q in raw_queries if str(q).strip()][: self.max_searxng_queries]
                if isinstance(raw_queries, list)
                else []
            )
            if not queries:
                err_sample: str = str(failed_results[0].get("error", ""))[:140]
                queries = parse_json_list(
                    self._call_ollama(
                        f"Generate up to {self.max_searxng_queries} concise web search queries to resolve this coding error. Return ONLY a JSON array.",
                        err_sample,
                        think=False,
                        temperature=0.1,
                    ),
                    fallback=[],
                    max_items=self.max_searxng_queries,
                )
            if queries:
                self._emit_status(f"Workspace Step 5 · Running {len(queries)} SearXNG recovery query(ies)...")
                q_res: List[Tuple[str, List[Dict[str, Any]]]] = []
                for q_str in queries[: self.max_searxng_queries]:
                    res = searxng_manager.search(q_str, max_results=3)
                    if res.get("status") == "success":
                        q_res.append((q_str, list(res.get("results", []) or [])[:3]))
                if q_res:
                    bullets: str = compress_search_snippets_bullets(q_res, max_bullets=6)
                    if bullets:
                        searxng_context = f"\nSearXNG Recovery Context:\n{bullets}"

        # Regenerate ONLY failing task_XX_<module>.md specs
        failed_indices: Set[int] = {int(r["index"]) for r in failed_results}
        err_by_idx: Dict[int, str] = {int(r["index"]): str(r.get("error", "")) for r in failed_results}
        failing_tasks: List[Dict[str, Any]] = []
        for t in tasks:
            t_idx: int = int(t["index"])
            if t_idx not in failed_indices:
                continue
            updated_task: Dict[str, Any] = dict(t)
            updated_task["extra_guidance"] = (
                f"Previous attempt error:\n{err_by_idx.get(t_idx, 'Unknown error')}\n"
                "Make sure SEARCH lines are copied CHARACTER-FOR-CHARACTER verbatim from Relevant Code Slice."
                f"{searxng_context}"
            )
            failing_tasks.append(updated_task)

        self._log_step(
            "🔁 Step 5 · Audit & Targeted Re-Plan",
            f"Retrying {len(failing_tasks)} failed module(s).\n{audit_summary}\n{searxng_context}".strip(),
        )
        return False, failing_tasks, audit_summary

    def run(self) -> None:
        if not self.model_name:
            self.request_failed.emit("No Ollama model configured for Workspace RAD engine.")
            return
        if not self.requirement_prompt:
            self.request_failed.emit("Workspace requirement prompt cannot be empty.")
            return
        if not self.workspace_dir.is_dir():
            self.request_failed.emit(f"Workspace directory not found: {self.workspace_dir}")
            return

        self.state_dir.mkdir(parents=True, exist_ok=True)
        modified_files: Dict[str, str] = {}
        final_status: str = "FAILED"
        audit_note: str = ""

        try:
            # Step 1 & Step 2 & Step 3
            tree_text, tree_entries = self._step1_generate_tree()
            if self._is_aborted:
                return
            master_plan_md: str = self._step2_master_plan(tree_text)
            if self._is_aborted:
                return
            tasks: List[Dict[str, Any]] = self._step3_breakdown_tasks(master_plan_md, tree_entries)
            if self._is_aborted:
                return

            latest_results_by_idx: Dict[int, Dict[str, Any]] = {}
            pending_tasks: List[Dict[str, Any]] = list(tasks)
            retry_cycle: int = 0

            while pending_tasks and not self._is_aborted:
                pass_results: List[Dict[str, Any]] = []
                for task in pending_tasks:
                    if self._is_aborted:
                        return
                    res = self._step4_execute_single_task(task)
                    latest_results_by_idx[int(res["index"])] = res
                    pass_results.append(res)
                    if res.get("status") == "SUCCESS":
                        modified_files[str(res["target_file"])] = str(res["verification"])

                all_results_snapshot: List[Dict[str, Any]] = [
                    latest_results_by_idx[k] for k in sorted(latest_results_by_idx.keys())
                ]
                passed, retry_tasks, audit_note = self._step5_audit_and_recover(tasks, all_results_snapshot)
                if passed or not retry_tasks:
                    final_status = "SUCCESS"
                    break

                retry_cycle += 1
                if retry_cycle >= self.max_retries:
                    final_status = "NEEDS USER ATTENTION"
                    break
                pending_tasks = retry_tasks

            if self._is_aborted:
                return

            # Step 6: Write final_report.md & emit UI status
            self._emit_status(f"Workspace Step 6/6 · Writing final_report.md ({final_status})...")
            all_final: List[Dict[str, Any]] = [
                latest_results_by_idx[k] for k in sorted(latest_results_by_idx.keys())
            ]
            blockers: List[str] = [
                f"- `{r['target_file']}`: {r['error']}"
                for r in all_final
                if r.get("status") != "SUCCESS"
            ]
            mod_lines: List[str] = [
                f"- `{r['target_file']}` — **{r['status']}** ({r['verification']})"
                for r in all_final
            ]
            final_report_md: str = "\n".join(
                [
                    f"# Workspace Final Report — {final_status}",
                    "",
                    f"- **Workspace:** `{self.workspace_dir.name}`",
                    f"- **Status:** `{final_status}`",
                    f"- **Retry Cycles Used:** {retry_cycle} / {self.max_retries}",
                    "",
                    "## Modified / Verified Files",
                    *(mod_lines or ["- No files modified."]),
                    "",
                    "## Unresolved Blockers",
                    *(blockers or ["- None."]),
                    "",
                    "## Audit Summary",
                    audit_note or "Completed workspace execution loop.",
                    "",
                    "State artifacts stored in `.local_agent/` (`tree.txt`, `master_plan.md`, `task_*.md`, `result_*.md`, `final_report.md`).",
                ]
            ).strip() + "\n"
            (self.state_dir / "final_report.md").write_text(final_report_md, encoding="utf-8")

            self.workspace_completed.emit(
                final_status,
                final_report_md,
                {
                    "status": final_status,
                    "workspace": str(self.workspace_dir),
                    "modified_files": list(modified_files.keys()),
                    "retries_used": retry_cycle,
                    "blockers": blockers,
                },
            )
        except Exception as exc:
            logger.error(f"[WorkspaceAgent] Execution failed: {exc}", exc_info=True)
            if not self._is_aborted:
                err_report: str = f"# Workspace Final Report — FAILED\n\nError: {exc}\n"
                try:
                    (self.state_dir / "final_report.md").write_text(err_report, encoding="utf-8")
                except Exception as write_exc:
                    logger.debug(f"Could not write fallback error final_report.md: {write_exc}")
                self.workspace_completed.emit(
                    "FAILED",
                    err_report,
                    {"status": "FAILED", "error": str(exc)},
                )
