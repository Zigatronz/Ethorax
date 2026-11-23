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
            self.filter_completed.emit(self.prompt, tool_registry.expand_tool_groups(keyword_matches))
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

            # Merge deterministic metadata keyword matches with SLM picks, then expand by tool group
            merged_raw: List[str] = list(selected)
            for kw_tool in keyword_matches:
                if kw_tool in valid_names and kw_tool not in merged_raw:
                    merged_raw.append(kw_tool)
            merged: List[str] = tool_registry.expand_tool_groups(merged_raw)

            elapsed_ms: float = (time.time() - start_time) * 1000.0
            logger.debug(
                f"SLM Filter completed in {elapsed_ms:.1f}ms -> SLM={selected} | Keyword={keyword_matches} | GroupExpanded={merged}"
            )
            if not self._is_aborted:
                self.filter_completed.emit(self.prompt, merged)

        except Exception as exc:
            if not self._is_aborted:
                logger.warning(f"SLM filter error ({self.model_name}): {exc}; falling back to keyword matches.")
                if keyword_matches:
                    self.filter_completed.emit(self.prompt, tool_registry.expand_tool_groups(keyword_matches))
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


class ToolPruneWorker(QThread):
    # Emits (session_id, remaining_active_tools, dropped_tools, processed_user_count)
    prune_completed: Signal = Signal(str, list, list, int)

    def __init__(
        self,
        session_id: str,
        message_chunk: List[Dict[str, Any]],
        active_tools: List[str],
        processed_user_count: int,
        host: str,
        port: int,
        model_name: str,
        keep_alive: str = "10m",
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.session_id: str = str(session_id or "").strip()
        self.message_chunk: List[Dict[str, Any]] = list(message_chunk or [])
        self.active_tools: List[str] = tool_registry.expand_tool_groups(list(active_tools or []))
        self.processed_user_count: int = int(processed_user_count)
        self.host: str = host
        self.port: int = port
        self.model_name: str = str(model_name or "").strip()
        self.keep_alive: str = keep_alive

    def run(self) -> None:
        # Evaluates the recent N-turn conversation chunk via SLM and keeps only groups needed for the current topic
        if not self.session_id or not self.active_tools or not self.message_chunk:
            logger.debug(
                f"[SLM Tool Pruner] Skipped session='{self.session_id}': "
                f"active_tools={len(self.active_tools)}, chunk_len={len(self.message_chunk)}"
            )
            return
        if not self.model_name:
            logger.debug(f"[SLM Tool Pruner] No SLM configured for session='{self.session_id}'; keeping active tools.")
            self.prune_completed.emit(self.session_id, self.active_tools, [], self.processed_user_count)
            return

        grouped_info: List[Dict[str, Any]] = tool_registry.get_grouped_tool_summaries(self.active_tools)
        if not grouped_info:
            self.prune_completed.emit(self.session_id, [], [], self.processed_user_count)
            return

        groups_lines: List[str] = []
        group_to_members: Dict[str, List[str]] = {}
        valid_groups: set[str] = set()
        valid_tools: set[str] = set()
        for g_entry in grouped_info:
            gid: str = str(g_entry["group"])
            valid_groups.add(gid)
            members: List[str] = []
            member_descs: List[str] = []
            for t in g_entry["tools"]:
                t_name: str = str(t["name"])
                members.append(t_name)
                valid_tools.add(t_name)
                member_descs.append(f"{t_name} ({t['description'][:85]})")
            group_to_members[gid] = members
            groups_lines.append(f"- {gid}: {', '.join(member_descs)}")

        transcript_lines: List[str] = []
        for idx, msg in enumerate(self.message_chunk, start=1):
            role: str = str(msg.get("role", "")).strip().lower()
            if role not in ("user", "assistant"):
                continue
            text: str = str(msg.get("content", "")).strip()
            if not text:
                continue
            speaker: str = "User" if role == "user" else "Assistant"
            transcript_lines.append(f"[{idx}] {speaker}: {text[:500]}")

        if not transcript_lines:
            self.prune_completed.emit(self.session_id, self.active_tools, [], self.processed_user_count)
            return

        logger.info(
            f"[SLM Tool Pruner] === Chunk Evaluation Start === session='{self.session_id}' "
            f"user_turn={self.processed_user_count} model='{self.model_name}' chunk_msgs={len(transcript_lines)}"
        )
        logger.debug(
            f"[SLM Tool Pruner] Chunk transcript for '{self.session_id}':\n" + "\n".join(transcript_lines)
        )
        logger.debug(
            f"[SLM Tool Pruner] Active tool groups evaluated ({len(valid_groups)} groups, {len(self.active_tools)} tools):\n"
            + "\n".join(groups_lines)
        )

        endpoint: str = f"http://{self.host}:{self.port}/api/generate"
        prune_prompt: str = (
            "You are a strict topic-based tool group selector for a desktop AI assistant.\n"
            "Read the conversation chunk and identify the main topic(s) being discussed.\n"
            "From the Active Tool Groups below, return ONLY the group IDs that are ACTUALLY RELEVANT or NEEDED "
            "for the current conversation topic.\n"
            "Rules:\n"
            "1. Exclude tool groups belonging to unrelated topics or platforms not involved in the current conversation "
            "(for example, if the conversation is about Discord, exclude WhatsApp/web/tasks/etc. unless relevant).\n"
            "2. Keep a group if it clearly matches the current topic or is directly needed to answer/act on it.\n"
            "3. If NO active tool groups are relevant to the current conversation, return [].\n"
            "4. Respond strictly with a JSON array of group ID strings from Active Tool Groups and nothing else.\n\n"
            f"Active Tool Groups:\n{chr(10).join(groups_lines)}\n\n"
            f"Conversation Chunk:\n{chr(10).join(transcript_lines)}\n\n"
            "Relevant Group IDs JSON:"
        )

        payload: Dict[str, Any] = {
            "model": self.model_name,
            "prompt": prune_prompt,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": 0.0,
                "num_predict": 160,
            },
        }

        start_ts: float = time.time()
        try:
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                resp_json: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))
                raw_text: str = str(resp_json.get("response", "")).strip()

            elapsed_ms: float = (time.time() - start_ts) * 1000.0
            logger.debug(
                f"[SLM Tool Pruner] Raw SLM response ({elapsed_ms:.0f}ms) for '{self.session_id}': {raw_text!r}"
            )

            selected_tokens: List[str] = self._parse_group_list(raw_text, valid_groups | valid_tools)
            tool_to_group, _group_to_tools = tool_registry.get_tool_group_mappings()

            kept_groups: set[str] = set()
            for token in selected_tokens:
                if token in valid_groups:
                    kept_groups.add(token)
                elif token in tool_to_group:
                    mapped_group: str = tool_to_group[token]
                    if mapped_group in valid_groups:
                        kept_groups.add(mapped_group)

            dropped_groups: List[str] = sorted(gid for gid in valid_groups if gid not in kept_groups)
            kept_groups_sorted: List[str] = sorted(kept_groups)

            for gid in kept_groups_sorted:
                logger.info(
                    f"[SLM Tool Pruner] KEEP group '{gid}' -> members={group_to_members.get(gid, [])}"
                )
            for gid in dropped_groups:
                logger.info(
                    f"[SLM Tool Pruner] DROP group '{gid}' -> dropping all members={group_to_members.get(gid, [])}"
                )

            remaining_raw: List[str] = [
                t_name
                for t_name in self.active_tools
                if tool_to_group.get(t_name, f"core:{t_name}") in kept_groups
            ]
            remaining: List[str] = tool_registry.expand_tool_groups(remaining_raw)
            remaining_set: set[str] = set(remaining)
            dropped: List[str] = [t for t in self.active_tools if t not in remaining_set]

            logger.info(
                f"[SLM Tool Pruner] === Chunk Evaluation End === session='{self.session_id}' "
                f"kept_groups={kept_groups_sorted} | dropped_groups={dropped_groups} | "
                f"dropped_tools({len(dropped)})={dropped} | remaining_tools({len(remaining)})={remaining}"
            )
            self.prune_completed.emit(self.session_id, remaining, dropped, self.processed_user_count)
        except Exception as exc:
            logger.warning(f"[SLM Tool Pruner] Failed for session '{self.session_id}': {exc}")

    def _parse_group_list(self, raw_text: str, valid_items: set[str]) -> List[str]:
        cleaned: str = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE).strip()
        # Also support {"keep_groups": [...]} if model wraps in a JSON object
        obj_match = re.search(r"\{[\s\S]*?\}", cleaned)
        if obj_match:
            try:
                obj_parsed: Any = json.loads(obj_match.group(0))
                if isinstance(obj_parsed, dict):
                    for key in ("keep_groups", "kept_groups", "relevant_groups", "groups", "tools"):
                        if isinstance(obj_parsed.get(key), list):
                            return [
                                str(x).strip()
                                for x in obj_parsed[key]
                                if str(x).strip() in valid_items
                            ]
            except Exception:
                pass

        arr_match = re.search(r"\[[\s\S]*?\]", cleaned)
        candidate: str = arr_match.group(0) if arr_match else cleaned
        try:
            parsed: Any = json.loads(candidate)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip() in valid_items]
        except Exception as exc:
            logger.debug(f"[SLM Tool Pruner] JSON array parse fallback triggered: {exc}")

        matched: List[str] = []
        for item in sorted(valid_items):
            if re.search(rf"(?<![A-Za-z0-9_:-]){re.escape(item)}(?![A-Za-z0-9_:-])", cleaned):
                matched.append(item)
        return matched


class ToolExtractor:
    # Thin backward-compatible facade delegating all tool queries, group expansion, and execution to ToolRegistry
    def get_all_tool_schemas(self) -> List[Dict[str, Any]]:
        return tool_registry.get_all_tool_schemas()

    def get_tool_summaries(self) -> List[Dict[str, str]]:
        return tool_registry.get_tool_summaries()

    def filter_schemas_by_names(self, tool_names: List[str]) -> List[Dict[str, Any]]:
        return tool_registry.filter_schemas_by_names(tool_names)

    def expand_tool_groups(self, tool_names: List[str]) -> List[str]:
        return tool_registry.expand_tool_groups(tool_names)

    def get_tool_group_mappings(self) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
        return tool_registry.get_tool_group_mappings()

    def execute_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        return tool_registry.execute(tool_name=tool_name, arguments=arguments, context=context)


# Global singleton tool extractor instance
tool_extractor: ToolExtractor = ToolExtractor()
