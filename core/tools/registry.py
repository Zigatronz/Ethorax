from __future__ import annotations
import inspect
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from core.extensions_core.loader import extension_manager
from core.logger import logger
from core.notification import theme_manager
from core.ui.settings.config_store import CONSTANTS_PATH


# Handler signature: (arguments, context) -> (result_dict, persist_chat_bool)
ToolHandler = Callable[[Dict[str, Any], Optional[Dict[str, Any]]], Tuple[Dict[str, Any], bool]]


def _load_english_stopwords() -> Set[str]:
    # Loads English stopwords from the stop-words package with safe missing-dependency fallback
    try:
        from stop_words import get_stop_words

        return set(get_stop_words("english"))
    except ImportError:
        from core.dependencies import notify_missing_dependency

        notify_missing_dependency("stop-words", "English stopword filtering")
        return set()


# Stopwords ignored during metadata-driven keyword matching
_STOPWORDS: Set[str] = _load_english_stopwords()

# Common HTTP URL detector for automatic fetch_webpage activation
_URL_PATTERN: re.Pattern[str] = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


class ToolRegistry:
    # Unified metadata-driven registry for core tools and dynamically loaded extension tools
    def __init__(self) -> None:
        self._core_handlers: Dict[str, ToolHandler] = {}
        self._core_ui_bound_overrides: Dict[str, bool] = {}
        self._core_notify_overrides: Dict[str, bool] = {}
        self._cached_metadata: Optional[List[Dict[str, Any]]] = None

    def invalidate_metadata_cache(self) -> None:
        self._cached_metadata = None

    def register_core_tool(
        self,
        name: str,
        ui_bound: Optional[bool] = None,
        notify_on_complete: Optional[bool] = None,
    ) -> Callable[[ToolHandler], ToolHandler]:
        # Decorator registering a core tool handler without hardcoded dispatch chains
        clean_name: str = str(name or "").strip()

        def _decorator(fn: ToolHandler) -> ToolHandler:
            if clean_name:
                self._core_handlers[clean_name] = fn
                if ui_bound is not None:
                    self._core_ui_bound_overrides[clean_name] = bool(ui_bound)
                if notify_on_complete is not None:
                    self._core_notify_overrides[clean_name] = bool(notify_on_complete)
            return fn

        return _decorator

    def _check_requirement(self, requirement: str) -> bool:
        # Evaluates declarative capability requirements declared in tool manifests
        req_key: str = str(requirement or "").strip().lower()
        if not req_key:
            return True
        if req_key == "searxng":
            try:
                from core.searxng import searxng_manager

                return bool(searxng_manager.is_available())
            except Exception:
                return False
        if req_key == "vlm":
            try:
                from core.ui.settings.config_store import get_configured_vlm_model

                return bool(get_configured_vlm_model())
            except Exception:
                return False
        return True

    def _requirements_satisfied(self, raw_tool: Dict[str, Any]) -> bool:
        reqs: Any = raw_tool.get("requires", [])
        if not isinstance(reqs, list) or not reqs:
            return True
        return all(self._check_requirement(str(r)) for r in reqs)

    def _load_raw_core_tools(self) -> List[Dict[str, Any]]:
        if not CONSTANTS_PATH.is_file():
            return []
        try:
            with open(CONSTANTS_PATH, "r", encoding="utf-8") as fh:
                data: Dict[str, Any] = json.load(fh)
            return [t for t in list(data.get("core_tools", []) or []) if isinstance(t, dict)]
        except Exception as exc:
            logger.error(f"Failed to read core_tools from constants.json: {exc}")
            return []

    def _strip_to_ollama_schema(self, raw_tool: Dict[str, Any]) -> Dict[str, Any]:
        # Returns clean Ollama-compatible tool schema stripped of Ethorax internal metadata keys
        return {
            "type": str(raw_tool.get("type", "function")),
            "function": dict(raw_tool.get("function", {})),
        }

    def get_core_tool_schemas(self, include_metadata: bool = False) -> List[Dict[str, Any]]:
        # Returns all currently available core tool schemas from constants.json
        results: List[Dict[str, Any]] = []
        for raw_tool in self._load_raw_core_tools():
            if not self._requirements_satisfied(raw_tool):
                continue
            results.append(dict(raw_tool) if include_metadata else self._strip_to_ollama_schema(raw_tool))
        return results

    def _is_raw_tool_allowed_on_surface(self, raw_tool: Dict[str, Any], surface: str = "default") -> bool:
        # Restricts tools declaring 'surfaces' (e.g. ['chat_ui']) from leaking into bots/RPC/headless surfaces
        raw_surfaces: Any = raw_tool.get("surfaces")
        if raw_surfaces is None:
            return True
        if isinstance(raw_surfaces, str):
            raw_surfaces = [raw_surfaces]
        if not isinstance(raw_surfaces, list) or not raw_surfaces:
            return True
        allowed: Set[str] = {str(s or "").strip().lower() for s in raw_surfaces if str(s or "").strip()}
        if not allowed or "all" in allowed:
            return True
        return str(surface or "default").strip().lower() in allowed

    def get_all_tool_metadata(self, force_refresh: bool = False, surface: str = "default") -> List[Dict[str, Any]]:
        # Aggregates core + enabled extension tool metadata and filters dynamic runtime requirements & surfaces live
        if force_refresh or self._cached_metadata is None:
            raw_combined: List[Dict[str, Any]] = []
            for raw_core in self._load_raw_core_tools():
                item: Dict[str, Any] = dict(raw_core)
                t_name: str = str(item.get("function", {}).get("name", "")).strip()
                if not str(item.get("group", "")).strip() and t_name:
                    item["group"] = f"core:{t_name}"
                raw_combined.append(item)

            enabled_exts: Dict[str, Dict[str, Any]] = extension_manager.get_enabled_extensions()
            for ext_id, manifest in enabled_exts.items():
                ext_group: str = f"ext:{ext_id}"
                for raw_tool in list(manifest.get("tools", []) or []):
                    if not isinstance(raw_tool, dict):
                        continue
                    if "function" in raw_tool and "name" in raw_tool["function"]:
                        ext_item: Dict[str, Any] = dict(raw_tool)
                        if not str(ext_item.get("group", "")).strip():
                            ext_item["group"] = ext_group
                        raw_combined.append(ext_item)

            self._cached_metadata = [dict(item) for item in raw_combined]

        return [
            dict(item)
            for item in self._cached_metadata
            if self._requirements_satisfied(item) and self._is_raw_tool_allowed_on_surface(item, surface=surface)
        ]

    def _resolve_tool_targets(self, raw_tool: Dict[str, Any]) -> Set[str]:
        # Resolves declared execution surfaces ('llm', 'prompt_overlay') with backward-compatible defaults
        explicit_targets: Set[str] = set()
        raw_targets: Any = raw_tool.get("targets")
        if isinstance(raw_targets, str):
            raw_targets = [raw_targets]
        if isinstance(raw_targets, list):
            for entry in raw_targets:
                token: str = str(entry or "").strip().lower()
                if token in ("both", "all"):
                    explicit_targets.update({"llm", "prompt_overlay"})
                elif token in ("llm", "chat"):
                    explicit_targets.add("llm")
                elif token in ("prompt_overlay", "overlay", "launcher"):
                    explicit_targets.add("prompt_overlay")

        has_explicit_bools: bool = ("llm_tool" in raw_tool) or ("prompt_overlay_tool" in raw_tool)
        if explicit_targets:
            targets: Set[str] = set(explicit_targets)
        elif has_explicit_bools:
            targets = set()
            if bool(raw_tool.get("llm_tool", True)):
                targets.add("llm")
            if bool(raw_tool.get("prompt_overlay_tool", False)):
                targets.add("prompt_overlay")
        else:
            # Backward-compatible default: all tools are LLM-capable; zero-required-arg action tools also appear in Prompt Overlay,
            # while read-only query tools (get_*, list_*) stay LLM-only unless explicitly opted in.
            targets = {"llm"}
            func_meta: Dict[str, Any] = dict(raw_tool.get("function") or {})
            func_name_low: str = str(func_meta.get("name", "")).strip().lower()
            params: Dict[str, Any] = dict(func_meta.get("parameters") or {})
            required_params: List[str] = list(params.get("required") or [])
            is_query_tool: bool = func_name_low.startswith(("get_", "list_"))
            if len(required_params) == 0 and not is_query_tool:
                targets.add("prompt_overlay")

        if "llm_tool" in raw_tool:
            if bool(raw_tool.get("llm_tool")):
                targets.add("llm")
            else:
                targets.discard("llm")
        if "prompt_overlay_tool" in raw_tool:
            if bool(raw_tool.get("prompt_overlay_tool")):
                targets.add("prompt_overlay")
            else:
                targets.discard("prompt_overlay")

        return targets

    def _is_raw_llm_tool(self, raw_tool: Dict[str, Any]) -> bool:
        return "llm" in self._resolve_tool_targets(raw_tool)

    def _is_raw_prompt_overlay_tool(self, raw_tool: Dict[str, Any]) -> bool:
        return "prompt_overlay" in self._resolve_tool_targets(raw_tool)

    def _find_raw_tool_metadata(self, tool_name: str) -> Optional[Dict[str, Any]]:
        clean: str = str(tool_name or "").strip()
        if not clean:
            return None
        for raw_tool in self.get_all_tool_metadata():
            if str(raw_tool.get("function", {}).get("name", "")).strip() == clean:
                return raw_tool
        for raw_tool in self._load_raw_core_tools():
            if str(raw_tool.get("function", {}).get("name", "")).strip() == clean:
                return raw_tool
        all_exts: Dict[str, Dict[str, Any]] = getattr(
            extension_manager,
            "extensions",
            extension_manager.get_enabled_extensions(),
        )
        for _ext_id, manifest in all_exts.items():
            for raw_tool in list(manifest.get("tools", []) or []):
                if isinstance(raw_tool, dict) and str(raw_tool.get("function", {}).get("name", "")).strip() == clean:
                    return raw_tool
        return None

    def is_llm_tool(self, tool_name: str) -> bool:
        raw_tool: Optional[Dict[str, Any]] = self._find_raw_tool_metadata(tool_name)
        return self._is_raw_llm_tool(raw_tool) if raw_tool is not None else False

    def is_prompt_overlay_tool(self, tool_name: str) -> bool:
        raw_tool: Optional[Dict[str, Any]] = self._find_raw_tool_metadata(tool_name)
        return self._is_raw_prompt_overlay_tool(raw_tool) if raw_tool is not None else False

    def should_notify_on_complete(self, tool_name: str, default: bool = True) -> bool:
        # Determines whether a tool should emit a completion toast notification after execution
        clean: str = str(tool_name or "").strip()
        if not clean:
            return default
        if clean in self._core_notify_overrides:
            return self._core_notify_overrides[clean]
        raw_tool: Optional[Dict[str, Any]] = self._find_raw_tool_metadata(clean)
        if raw_tool is not None and "notify_on_complete" in raw_tool:
            return bool(raw_tool.get("notify_on_complete"))
        return default

    def get_prompt_overlay_tools(self) -> List[Dict[str, Any]]:
        # Returns all tools declared (or defaulted) as Prompt Overlay tools without requiring duplicate manifests
        friendly_aliases: Dict[str, str] = {
            "open_settings": "open settings",
            "open_cookie_jar": "open cookiejar",
            "open_discord_bot_wizard": "open discord bot",
            "discord_bot_status": "discord bot status",
            "clear_chat_history": "clear chat history",
            "create_extension": "create new extension",
            "reload_extensions": "reload extensions",
            "restart_app": "restart ethorax",
            "restart_app_with_admin": "restart ethorax as admin",
            "list_mesh_peers": "list mesh peers",
            "exit_app": "exit ethorax",
        }
        results: List[Dict[str, Any]] = []
        for raw_tool in self.get_all_tool_metadata():
            if not self._is_raw_prompt_overlay_tool(raw_tool):
                continue
            func: Dict[str, Any] = dict(raw_tool.get("function") or {})
            name: str = str(func.get("name", "")).strip()
            if not name:
                continue
            custom_label: str = str(raw_tool.get("prompt_overlay_label", "")).strip()
            display_label: str = custom_label or friendly_aliases.get(name, name.replace("_", " "))
            results.append({
                "tool_name": name,
                "display": display_label,
                "description": str(func.get("description", "")),
                "notify_on_complete": self.should_notify_on_complete(name, default=True),
            })
        return results

    def get_all_tool_schemas(self, surface: str = "default") -> List[Dict[str, Any]]:
        # Aggregates clean Ollama-ready schemas for LLM-eligible core tools and enabled extensions
        return [
            self._strip_to_ollama_schema(t)
            for t in self.get_all_tool_metadata(surface=surface)
            if self._is_raw_llm_tool(t)
        ]

    def get_tool_summaries(self) -> List[Dict[str, str]]:
        # Produces compact name + description summaries for SLM filtering and UI panels
        summaries: List[Dict[str, str]] = []
        for schema in self.get_all_tool_schemas():
            func_data: Dict[str, Any] = schema.get("function", {})
            name: str = str(func_data.get("name", "")).strip()
            desc: str = str(func_data.get("description", "")).strip()
            if name:
                summaries.append({"name": name, "description": desc})
        return summaries

    def filter_schemas_by_names(self, tool_names: List[str]) -> List[Dict[str, Any]]:
        # Returns Ollama-ready tool schemas matching the requested tool names
        name_set: Set[str] = set(tool_names)
        return [
            schema
            for schema in self.get_all_tool_schemas()
            if schema.get("function", {}).get("name") in name_set
        ]

    def get_tool_group_mappings(self) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
        # Builds (tool_to_group, group_to_tools) mappings across declared core tools and available tools
        tool_to_group: Dict[str, str] = {}
        group_to_tools: Dict[str, List[str]] = {}
        available_names: Set[str] = set()

        for raw_tool in self.get_all_tool_metadata():
            if not self._is_raw_llm_tool(raw_tool):
                continue
            func_obj: Dict[str, Any] = dict(raw_tool.get("function", {}) or {})
            name: str = str(func_obj.get("name", "")).strip()
            if not name:
                continue
            available_names.add(name)
            group_id: str = str(raw_tool.get("group", "")).strip() or f"core:{name}"
            tool_to_group[name] = group_id
            members: List[str] = group_to_tools.setdefault(group_id, [])
            if name not in members:
                members.append(name)

        for raw_core in self._load_raw_core_tools():
            func_obj = dict(raw_core.get("function", {}) or {})
            name = str(func_obj.get("name", "")).strip()
            if not name:
                continue
            group_id = str(raw_core.get("group", "")).strip() or f"core:{name}"
            tool_to_group.setdefault(name, group_id)
            members = group_to_tools.setdefault(group_id, [])
            if name not in members:
                members.append(name)

        return tool_to_group, group_to_tools

    def expand_tool_groups(self, tool_names: List[str]) -> List[str]:
        # Expands selected tool names to all sibling group members mapped in get_tool_group_mappings
        if not tool_names:
            return []
        tool_to_group, group_to_tools = self.get_tool_group_mappings()
        expanded: List[str] = []
        seen: Set[str] = set()
        for raw_name in tool_names:
            clean: str = str(raw_name or "").strip()
            if not clean or clean not in tool_to_group:
                continue
            group_id: str = tool_to_group[clean]
            for member in group_to_tools.get(group_id, [clean]):
                if member and member not in seen:
                    seen.add(member)
                    expanded.append(member)
        return expanded

    def get_grouped_tool_summaries(self, tool_names: List[str]) -> List[Dict[str, Any]]:
        # Returns structured group summaries for the given active tool names (used by SLM pruning)
        expanded: List[str] = self.expand_tool_groups(tool_names)
        if not expanded:
            return []
        expanded_set: Set[str] = set(expanded)
        grouped: Dict[str, List[Dict[str, str]]] = {}
        group_order: List[str] = []
        for raw_tool in self.get_all_tool_metadata():
            func_obj: Dict[str, Any] = dict(raw_tool.get("function", {}) or {})
            name: str = str(func_obj.get("name", "")).strip()
            if not name or name not in expanded_set:
                continue
            group_id: str = str(raw_tool.get("group", "")).strip() or f"core:{name}"
            if group_id not in grouped:
                grouped[group_id] = []
                group_order.append(group_id)
            grouped[group_id].append({
                "name": name,
                "description": str(func_obj.get("description", "")).strip(),
            })
        return [
            {
                "group": gid,
                "tools": grouped[gid],
            }
            for gid in group_order
        ]

    def is_ui_bound_tool(self, tool_name: str) -> bool:
        # Determines whether a tool must execute on the Qt GUI main thread via declarative manifest metadata
        clean: str = str(tool_name or "").strip()
        if not clean:
            return False
        if clean in self._core_ui_bound_overrides:
            return self._core_ui_bound_overrides[clean]
        for raw_tool in self._load_raw_core_tools():
            if str(raw_tool.get("function", {}).get("name", "")).strip() == clean:
                return bool(raw_tool.get("ui_bound", False))
        all_exts: Dict[str, Dict[str, Any]] = getattr(
            extension_manager,
            "extensions",
            extension_manager.get_enabled_extensions(),
        )
        for _ext_id, manifest in all_exts.items():
            for raw_tool in list(manifest.get("tools", []) or []):
                if not isinstance(raw_tool, dict):
                    continue
                if str(raw_tool.get("function", {}).get("name", "")).strip() == clean:
                    return bool(raw_tool.get("ui_bound", False))
        return False

    def match_keyword_tools(
        self,
        prompt: str,
        tool_summaries: Optional[List[Dict[str, str]]] = None,
        max_tools: int = 8,
    ) -> List[str]:
        # Matches candidate tools dynamically using manifest 'keywords', tool names, and descriptions
        clean_prompt: str = str(prompt or "").strip().lower()
        if not clean_prompt:
            return []

        raw_tokens: List[str] = re.findall(r"[a-z0-9_]+", clean_prompt)
        all_tokens: Set[str] = set(raw_tokens)
        meaningful_tokens: Set[str] = {t for t in raw_tokens if t not in _STOPWORDS and len(t) >= 2}
        has_url: bool = bool(_URL_PATTERN.search(clean_prompt))
        has_image_attachment: bool = (
            "[attached image" in clean_prompt or "userdata/history/attachments/img_" in clean_prompt
        )
        has_pdf_attachment: bool = (
            "[attached pdf" in clean_prompt or "userdata/history/attachments/pdf_" in clean_prompt
        )

        allowed_names: Optional[Set[str]] = None
        if tool_summaries is not None:
            allowed_names = {
                str(item.get("name", "")).strip()
                for item in tool_summaries
                if isinstance(item, dict) and str(item.get("name", "")).strip()
            }

        scored: List[Tuple[int, str]] = []
        for raw_tool in self.get_all_tool_metadata():
            if not self._is_raw_llm_tool(raw_tool):
                continue
            func_obj: Dict[str, Any] = dict(raw_tool.get("function", {}) or {})
            name: str = str(func_obj.get("name", "")).strip()
            if not name:
                continue
            if allowed_names is not None and name not in allowed_names:
                continue
            # Attachment-gated tools must never trigger unless the matching attachment is actually present
            if name == "analyze_image" and not has_image_attachment:
                continue
            if name == "read_pdf" and not has_pdf_attachment:
                continue

            score: int = 0
            name_lower: str = name.lower()
            if name_lower in clean_prompt:
                score += 12

            # Direct attachment & URL signals
            if has_url and name == "fetch_webpage":
                score += 12
            if has_image_attachment and name == "analyze_image":
                score += 14
            if has_pdf_attachment and name == "read_pdf":
                score += 14

            # Score manifest-declared keywords (supports both single words and multi-word phrases)
            manifest_keywords: List[str] = [
                str(k).strip().lower()
                for k in list(raw_tool.get("keywords", []) or [])
                if str(k).strip()
            ]
            for kw in manifest_keywords:
                if " " in kw:
                    if kw in clean_prompt:
                        score += 6
                elif kw in all_tokens:
                    score += 4

            # Score tool name components and description words for extensions without custom keywords
            name_parts: Set[str] = {p for p in name_lower.split("_") if p not in _STOPWORDS and len(p) >= 3}
            for part in name_parts:
                if part in meaningful_tokens:
                    score += 3

            desc_lower: str = str(func_obj.get("description", "")).lower()
            desc_tokens: Set[str] = {
                t for t in re.findall(r"[a-z0-9_]+", desc_lower) if t not in _STOPWORDS and len(t) >= 4
            }
            overlap: int = len(meaningful_tokens & desc_tokens)
            if overlap >= 2:
                score += min(4, overlap)

            if score >= 4:
                scored.append((score, name))

        scored.sort(key=lambda item: (-item[0], item[1]))
        selected: List[str] = [name for _score, name in scored[:max_tools]]
        return selected

    def evaluate_tier0_routing(
        self,
        prompt: str,
        tool_summaries: Optional[List[Dict[str, str]]] = None,
        high_confidence_threshold: int = 8,
    ) -> Dict[str, Any]:
        # Tier-0 zero-VRAM deterministic router returning confidence classification ('high', 'ambiguous', or 'none')
        clean_prompt: str = str(prompt or "").strip().lower()
        if not clean_prompt:
            return {"confidence": "none", "top_score": 0, "matched_tools": [], "expanded_tools": []}

        raw_tokens: List[str] = re.findall(r"[a-z0-9_]+", clean_prompt)
        all_tokens: Set[str] = set(raw_tokens)
        meaningful_tokens: Set[str] = {t for t in raw_tokens if t not in _STOPWORDS and len(t) >= 2}
        has_url: bool = bool(_URL_PATTERN.search(clean_prompt))
        has_image_attachment: bool = (
            "[attached image" in clean_prompt or "userdata/history/attachments/img_" in clean_prompt
        )
        has_pdf_attachment: bool = (
            "[attached pdf" in clean_prompt or "userdata/history/attachments/pdf_" in clean_prompt
        )

        allowed_names: Optional[Set[str]] = None
        if tool_summaries is not None:
            allowed_names = {
                str(item.get("name", "")).strip()
                for item in tool_summaries
                if isinstance(item, dict) and str(item.get("name", "")).strip()
            }

        is_file_ext_context: bool = bool(
            re.search(
                r"\b(?:file|files|new\s+file)\b.{0,45}\bextension\b|\bextension\b.{0,24}\.[a-z0-9]{1,8}\b",
                clean_prompt,
            )
        ) and not bool(
            re.search(
                r"\b(?:ethorax\s+extension|plugin|plugins|addon|addons|create_extension|manage_extension|reload_extensions|open_extension_folder)\b",
                clean_prompt,
            )
        )

        scored: List[Tuple[int, str, str]] = []
        for raw_tool in self.get_all_tool_metadata():
            if not self._is_raw_llm_tool(raw_tool):
                continue
            func_obj: Dict[str, Any] = dict(raw_tool.get("function", {}) or {})
            name: str = str(func_obj.get("name", "")).strip()
            if not name or (allowed_names is not None and name not in allowed_names):
                continue
            # Attachment-gated tools must never trigger without matching attachments
            if name == "analyze_image" and not has_image_attachment:
                continue
            if name == "read_pdf" and not has_pdf_attachment:
                continue

            group_id: str = str(raw_tool.get("group", "")).strip() or f"core:{name}"
            ignore_ext_word: bool = is_file_ext_context and group_id in ("extensions", "workspace_folders")

            score: int = 0
            name_lower: str = name.lower()
            if name_lower in clean_prompt:
                score += 12
            if has_url and name == "fetch_webpage":
                score += 12
            if has_image_attachment and name == "analyze_image":
                score += 14
            if has_pdf_attachment and name == "read_pdf":
                score += 14

            manifest_keywords: List[str] = [
                str(k).strip().lower()
                for k in list(raw_tool.get("keywords", []) or [])
                if str(k).strip()
            ]
            for kw in manifest_keywords:
                if ignore_ext_word and kw in ("extension", "extensions"):
                    continue
                if " " in kw:
                    if kw in clean_prompt:
                        score += 6
                elif kw in all_tokens:
                    score += 4

            name_parts: Set[str] = {p for p in name_lower.split("_") if p not in _STOPWORDS and len(p) >= 3}
            for part in name_parts:
                if ignore_ext_word and part in ("extension", "extensions"):
                    continue
                if part in meaningful_tokens:
                    score += 3

            desc_lower: str = str(func_obj.get("description", "")).lower()
            desc_tokens: Set[str] = {
                t for t in re.findall(r"[a-z0-9_]+", desc_lower) if t not in _STOPWORDS and len(t) >= 4
            }
            if ignore_ext_word:
                desc_tokens.discard("extension")
                desc_tokens.discard("extensions")
            overlap: int = len(meaningful_tokens & desc_tokens)
            if overlap >= 2:
                score += min(4, overlap)

            if score >= 3:
                scored.append((score, name, group_id))

        scored.sort(key=lambda item: (-item[0], item[1]))
        top_score: int = scored[0][0] if scored else 0

        # Select top distinct groups to prevent context bloat from generic verb collisions
        group_best: Dict[str, Tuple[int, str]] = {}
        for s_val, t_name, g_id in scored:
            if g_id not in group_best or s_val > group_best[g_id][0]:
                group_best[g_id] = (s_val, t_name)

        ranked_groups: List[Tuple[int, str, str]] = sorted(
            [(sc, tn, gid) for gid, (sc, tn) in group_best.items()],
            key=lambda item: (-item[0], item[1]),
        )

        if top_score >= high_confidence_threshold:
            min_group_score: int = max(8, int(top_score * 0.20)) if top_score >= 20 else 4
            strong_groups: List[str] = [
                tn for sc, tn, _gid in ranked_groups if sc >= min_group_score
            ][:4]
            if not strong_groups and ranked_groups:
                strong_groups = [ranked_groups[0][1]]
            confidence: str = "high"
            chosen: List[str] = strong_groups
        elif scored:
            confidence = "ambiguous"
            chosen = [tn for sc, tn, _gid in ranked_groups if sc >= 3][:4]
        else:
            confidence = "none"
            chosen = []

        expanded: List[str] = self.expand_tool_groups(chosen)
        return {
            "confidence": confidence,
            "top_score": top_score,
            "matched_tools": chosen,
            "expanded_tools": expanded,
        }

    def get_all_grouped_summaries(
        self,
        exclude_tools: Optional[Set[str]] = None,
    ) -> List[Dict[str, Any]]:
        # Returns compact summaries for ALL available LLM tool groups (used by Tier-1 SLM group classifier)
        blocked: Set[str] = set(exclude_tools or ())
        all_names: List[str] = [
            str(t.get("function", {}).get("name", "")).strip()
            for t in self.get_all_tool_metadata()
            if self._is_raw_llm_tool(t)
            and str(t.get("function", {}).get("name", "")).strip()
            and str(t.get("function", {}).get("name", "")).strip() not in blocked
        ]
        return self.get_grouped_tool_summaries(all_names)

    def execute(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        # Dispatches execution to a registered core handler or an enabled extension module
        clean_name: str = str(tool_name or "").strip()
        safe_args: Dict[str, Any] = dict(arguments or {})
        logger.info(f"Executing tool: '{clean_name}' with arguments: {safe_args}")

        core_handler: Optional[ToolHandler] = self._core_handlers.get(clean_name)
        if core_handler is not None:
            try:
                return core_handler(safe_args, context)
            except Exception as exc:
                logger.error(f"Error executing core tool '{clean_name}': {exc}", exc_info=True)
                theme_manager.play_sound("error")
                return {"status": "error", "message": str(exc)}, True

        # Dispatch to enabled extensions
        enabled_exts: Dict[str, Dict[str, Any]] = extension_manager.get_enabled_extensions()
        for ext_id, manifest in enabled_exts.items():
            tools: List[Dict[str, Any]] = list(manifest.get("tools", []) or [])
            for t in tools:
                if t.get("function", {}).get("name") == clean_name:
                    persist_chat: bool = True
                    main_py_path: Path = Path(manifest["_main_file"])

                    if not main_py_path.is_file():
                        logger.error(f"Missing main entrypoint for extension '{ext_id}': {main_py_path}")
                        theme_manager.play_sound("error")
                        return {"status": "error", "message": f"Missing entrypoint {main_py_path}"}, persist_chat

                    try:
                        logger.debug(
                            f"Dispatching extension tool '{clean_name}' on extension '{ext_id}' with args={safe_args}"
                        )
                        module = extension_manager.get_module(ext_id)
                        if module is None:
                            err_msg: str = f"Failed to load module for extension '{ext_id}' ({main_py_path})"
                            logger.error(err_msg)
                            theme_manager.play_sound("error")
                            return {"status": "error", "message": err_msg}, persist_chat

                        named_fn = getattr(module, clean_name, None)
                        execute_fn = getattr(module, "execute", None)
                        run_fn = getattr(module, "run", None)

                        def _invoke_ext_fn(target_fn: Callable[..., Any], raw_kwargs: Dict[str, Any]) -> Any:
                            call_kwargs: Dict[str, Any] = dict(raw_kwargs)
                            try:
                                sig = inspect.signature(target_fn)
                                accepts_var_kw: bool = any(
                                    p.kind == inspect.Parameter.VAR_KEYWORD
                                    for p in sig.parameters.values()
                                )
                                if not accepts_var_kw:
                                    valid_keys: Set[str] = {
                                        p_name
                                        for p_name, p_obj in sig.parameters.items()
                                        if p_obj.kind
                                        in (
                                            inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                            inspect.Parameter.KEYWORD_ONLY,
                                        )
                                    }
                                    dropped: List[str] = [k for k in call_kwargs if k not in valid_keys]
                                    if dropped:
                                        logger.debug(
                                            f"Extension '{ext_id}.{clean_name}' ignoring unexpected kwargs: {dropped}"
                                        )
                                        call_kwargs = {k: v for k, v in call_kwargs.items() if k in valid_keys}
                            except (TypeError, ValueError):
                                pass
                            return target_fn(**call_kwargs)

                        if callable(named_fn):
                            result: Any = _invoke_ext_fn(named_fn, safe_args)
                            logger.info(f"Extension '{ext_id}.{clean_name}()' executed: {result}")
                        elif callable(execute_fn):
                            result = _invoke_ext_fn(execute_fn, safe_args)
                            logger.info(f"Extension '{ext_id}.execute()' executed for '{clean_name}': {result}")
                        elif callable(run_fn):
                            result = _invoke_ext_fn(run_fn, safe_args)
                            logger.info(f"Extension '{ext_id}.run()' executed for '{clean_name}': {result}")
                        else:
                            err_msg = (
                                f"Extension '{ext_id}' has no callable '{clean_name}()', 'execute()', "
                                f"or 'run()' function in {main_py_path}"
                            )
                            logger.error(err_msg)
                            theme_manager.play_sound("error")
                            return {"status": "error", "message": err_msg}, persist_chat

                        if isinstance(result, dict) and "status" in result:
                            if str(result.get("status", "")).lower() == "error":
                                err_detail: str = str(result.get("message", "Extension tool returned error"))
                                logger.error(f"Extension tool '{ext_id}.{clean_name}' returned error: {err_detail}")
                                theme_manager.play_sound("error")
                            return result, persist_chat

                        return {"status": "success", "result": result}, persist_chat
                    except Exception as exc:
                        logger.error(
                            f"Error executing extension tool '{clean_name}' in '{ext_id}': {exc}",
                            exc_info=True,
                        )
                        theme_manager.play_sound("error")
                        return {"status": "error", "message": str(exc)}, persist_chat

        logger.error(f"Tool '{clean_name}' was requested but not recognized in system or enabled extensions")
        theme_manager.play_sound("error")
        return {"status": "error", "message": f"Tool '{clean_name}' not recognized"}, True


# Global singleton registry instance
tool_registry: ToolRegistry = ToolRegistry()

# Convenience decorator bound to the global registry
register_core_tool = tool_registry.register_core_tool
