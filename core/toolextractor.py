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
        keep_alive: str = "2m",
        recent_context: str = "",
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.prompt: str = prompt
        self.tool_summaries: List[Dict[str, str]] = tool_summaries
        self.host: str = host
        self.port: int = port
        self.model_name: str = model_name
        self.keep_alive: str = keep_alive
        self.recent_context: str = str(recent_context or "").strip()
        self._is_aborted: bool = False

    def abort(self) -> None:
        self._is_aborted = True

    def run(self) -> None:
        # Tier-1 on-submit SLM group classifier: routes ambiguous prompts using compact Group IDs
        if not self.prompt.strip() or not self.tool_summaries:
            self.filter_completed.emit(self.prompt, [])
            return

        tier0: Dict[str, Any] = tool_registry.evaluate_tier0_routing(
            prompt=self.prompt,
            tool_summaries=self.tool_summaries,
        )
        keyword_expanded: List[str] = list(tier0.get("expanded_tools", []))

        if not str(self.model_name or "").strip():
            self.filter_completed.emit(self.prompt, keyword_expanded)
            return

        clean_prompt_low: str = self.prompt.lower()
        has_img: bool = (
            "[attached image" in clean_prompt_low
            or "userdata/history/attachments/img_" in clean_prompt_low
        )
        has_pdf: bool = (
            "[attached pdf" in clean_prompt_low
            or "userdata/history/attachments/pdf_" in clean_prompt_low
        )
        excluded: set[str] = set()
        if not has_img:
            excluded.add("analyze_image")
        if not has_pdf:
            excluded.add("read_pdf")

        grouped_all: List[Dict[str, Any]] = tool_registry.get_all_grouped_summaries(exclude_tools=excluded)
        if not grouped_all:
            self.filter_completed.emit(self.prompt, keyword_expanded)
            return

        group_lines: List[str] = []
        valid_groups: set[str] = set()
        valid_tools: set[str] = set()
        for g_entry in grouped_all:
            gid: str = str(g_entry["group"])
            valid_groups.add(gid)
            members: List[str] = []
            for t in g_entry["tools"]:
                t_name: str = str(t["name"])
                valid_tools.add(t_name)
                members.append(f"{t_name}: {t['description'][:70]}")
            group_lines.append(f"- {gid} -> [{'; '.join(members)}]")

        context_block: str = ""
        if self.recent_context:
            context_block = f"Previous Assistant Turn (for pronoun/follow-up context):\n{self.recent_context[:450]}\n\n"

        endpoint: str = f"http://{self.host}:{self.port}/api/generate"
        slm_prompt: str = (
            "You are a fast tool-group router for a desktop AI assistant.\n"
            "Given the user's prompt, select ONLY the tool group IDs needed to fulfill it.\n"
            "Rules:\n"
            "1. If the user asks to look something up online, search the web, check current info, or verify facts on the internet (even alongside personal questions), select 'web'.\n"
            "2. Personal memory recall is handled automatically; never output 'memory'.\n"
            "3. If the prompt involves multi-step arithmetic, formulas, algebra, geometry, percentages, or numerical calculations, select 'calculator'.\n"
            "4. If the prompt is pure conversation, coding, or general knowledge needing no tools, return [].\n"
            "5. Respond strictly with a JSON array of group IDs (e.g. [\"web\"]) and nothing else.\n\n"
            f"Available Tool Groups:\n{chr(10).join(group_lines)}\n\n"
            f"{context_block}"
            f"User Prompt: \"{self.prompt}\"\n\n"
            "Selected Group IDs JSON:"
        )

        payload: Dict[str, Any] = {
            "model": self.model_name,
            "prompt": slm_prompt,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": 0.0,
                "num_predict": 96,
            },
        }

        start_time: float = time.time()
        logger.info(
            f"[Tier-1 SLM Router] Classifying ambiguous prompt via '{self.model_name}' "
            f"(tier0_score={tier0.get('top_score')}, prompt='{self.prompt[:70]}')"
        )

        try:
            raw_data: bytes = json.dumps(payload).encode("utf-8")
            req: urllib.request.Request = urllib.request.Request(
                endpoint,
                data=raw_data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15.0) as response:
                if self._is_aborted:
                    logger.debug("[Tier-1 SLM Router] Request aborted after HTTP response")
                    return
                resp_json: Dict[str, Any] = json.loads(response.read().decode("utf-8"))
                raw_text: str = str(resp_json.get("response", "")).strip()

            selected_tokens: List[str] = self._parse_tool_list(raw_text, valid_groups | valid_tools)
            tool_to_group, group_to_tools = tool_registry.get_tool_group_mappings()

            resolved_raw: List[str] = []
            for token in selected_tokens:
                if token in group_to_tools:
                    resolved_raw.extend(group_to_tools[token])
                elif token in tool_to_group:
                    resolved_raw.append(token)

            merged: List[str] = tool_registry.expand_tool_groups(resolved_raw)
            elapsed_ms: float = (time.time() - start_time) * 1000.0
            logger.info(
                f"[Tier-1 SLM Router] Completed in {elapsed_ms:.0f}ms -> raw={raw_text!r} | "
                f"selected={selected_tokens} | expanded_tools={merged}"
            )
            if not self._is_aborted:
                self.filter_completed.emit(self.prompt, merged)

        except Exception as exc:
            if not self._is_aborted:
                logger.warning(
                    f"[Tier-1 SLM Router] Error ({self.model_name}): {exc}; falling back to Tier-0={keyword_expanded}"
                )
                if keyword_expanded:
                    self.filter_completed.emit(self.prompt, keyword_expanded)
                else:
                    self.filter_failed.emit(str(exc))

    def _parse_tool_list(self, raw_text: str, valid_names: set[str]) -> List[str]:
        cleaned: str = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE).strip()
        match = re.search(r"\[[\s\S]*?\]", cleaned)
        candidate: str = match.group(0) if match else cleaned
        try:
            parsed: Any = json.loads(candidate)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip() in valid_names]
        except Exception as exc:
            logger.debug(f"[Tier-1 SLM Router] JSON parse fallback triggered: {exc}")
        return [
            name
            for name in sorted(valid_names)
            if re.search(rf"(?<![A-Za-z0-9_:-]){re.escape(name)}(?![A-Za-z0-9_:-])", cleaned)
        ]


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
        keep_alive: str = "2m",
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

    def get_prompt_overlay_tools(self) -> List[Dict[str, Any]]:
        return tool_registry.get_prompt_overlay_tools()

    def should_notify_on_complete(self, tool_name: str, default: bool = True) -> bool:
        return tool_registry.should_notify_on_complete(tool_name, default=default)

    def is_llm_tool(self, tool_name: str) -> bool:
        return tool_registry.is_llm_tool(tool_name)

    def is_prompt_overlay_tool(self, tool_name: str) -> bool:
        return tool_registry.is_prompt_overlay_tool(tool_name)

    def get_tool_summaries(self) -> List[Dict[str, str]]:
        return tool_registry.get_tool_summaries()

    def filter_schemas_by_names(self, tool_names: List[str]) -> List[Dict[str, Any]]:
        return tool_registry.filter_schemas_by_names(tool_names)

    def expand_tool_groups(self, tool_names: List[str]) -> List[str]:
        return tool_registry.expand_tool_groups(tool_names)

    def get_tool_group_mappings(self) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
        return tool_registry.get_tool_group_mappings()

    def get_all_grouped_summaries(self) -> List[Dict[str, Any]]:
        return tool_registry.get_all_grouped_summaries()

    def evaluate_tier0_routing(
        self,
        prompt: str,
        tool_summaries: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        return tool_registry.evaluate_tier0_routing(prompt=prompt, tool_summaries=tool_summaries)

    def execute_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        return tool_registry.execute(tool_name=tool_name, arguments=arguments, context=context)


# Global singleton tool extractor instance
tool_extractor: ToolExtractor = ToolExtractor()
