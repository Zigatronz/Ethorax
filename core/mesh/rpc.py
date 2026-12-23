from __future__ import annotations
import base64
import json
import re
import time
import urllib.error
from typing import Any, Dict, List, Optional, Set, Tuple
from core.logger import logger
from core.mesh.crypto import (
    CRYPTO_AVAILABLE,
    decrypt_aes_gcm,
    encrypt_aes_gcm,
)
from core.mesh.network import http_post_json


class MeshRpcMixin():
    # Encrypted runtime RPC transport, action dispatcher, and remote chat/SLM execution mixin

    def _http_post_json(self, url: str, payload: Dict[str, Any], timeout: float = 10.0) -> Dict[str, Any]:
        return http_post_json(url, payload, timeout=timeout)

    def send_rpc(
        self,
        target_peer: str,
        action: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: float = 20.0,
    ) -> Tuple[bool, Dict[str, Any], str]:
        # Encrypts and dispatches an authenticated AES-128-GCM RPC command to a paired peer
        if not CRYPTO_AVAILABLE:
            return False, {}, "Python 'cryptography' library is not installed."

        peer_id: Optional[str] = self.resolve_peer_id(target_peer)  # type: ignore[attr-defined]
        if peer_id is None:
            return False, {}, f"Paired peer '{target_peer}' not found."

        with self._lock:  # type: ignore[attr-defined]
            peer_info: Optional[Dict[str, Any]] = self._paired_peers.get(peer_id)  # type: ignore[attr-defined]
        if peer_info is None:
            return False, {}, f"Paired peer '{target_peer}' key not available."

        route: Optional[Tuple[str, int]] = self._get_or_discover_route(peer_id)  # type: ignore[attr-defined]
        if route is None:
            return False, {}, f"Peer '{peer_info['display_name']}' is currently offline or unreachable on LAN."

        ip, port = route
        self_id, self_name = self.get_node_identity()  # type: ignore[attr-defined]
        peer_key: bytes = base64.b64decode(peer_info["perm_key"].encode("ascii"))

        inner_payload: Dict[str, Any] = {
            "action": action,
            "payload": payload or {},
            "timestamp": time.time(),
            "sender_hostname": self_name,
        }
        packet_b64: str = encrypt_aes_gcm(
            key=peer_key,
            payload_dict=inner_payload,
            associated_data=self_id.encode("utf-8"),
        )
        envelope: Dict[str, str] = {
            "sender_id": self_id,
            "packet": packet_b64,
        }

        try:
            raw_resp = self._http_post_json(f"http://{ip}:{port}/rpc", envelope, timeout=timeout)
        except urllib.error.HTTPError as http_err:
            if http_err.code == 403:
                return False, {}, "Remote peer rejected request (403 Forbidden: unpaired)."
            if http_err.code == 401:
                return False, {}, "Remote peer rejected request (401 Unauthorized: authentication failed)."
            return False, {}, f"Remote RPC error (HTTP {http_err.code})."
        except Exception as exc:
            # Invalidate stale IP route on connection failure
            with self._lock:  # type: ignore[attr-defined]
                self._routing_cache.pop(peer_id, None)  # type: ignore[attr-defined]
            self.peers_updated.emit()  # type: ignore[attr-defined]
            return False, {}, f"Could not reach peer '{peer_info['display_name']}' at {ip}:{port}: {exc}"

        try:
            resp_packet: str = str(raw_resp.get("packet", ""))
            decrypted_resp: Dict[str, Any] = decrypt_aes_gcm(
                key=peer_key,
                packet_b64=resp_packet,
                associated_data=peer_id.encode("utf-8"),
            )
            return True, decrypted_resp, ""
        except Exception as exc:
            return False, {}, f"Failed to decrypt peer response: {exc}"

    def handle_rpc(self, body: Dict[str, Any], client_ip: str) -> Tuple[int, Dict[str, Any]]:
        # Decrypts, verifies replay timestamp (+/-30s), dispatches RPC action, and encrypts response
        if not CRYPTO_AVAILABLE:
            return 503, {"error": "Cryptography backend unavailable."}

        sender_id: str = str(body.get("sender_id", "")).strip()
        packet_b64: str = str(body.get("packet", "")).strip()

        if not sender_id or not packet_b64:
            return 400, {"error": "Missing sender_id or packet."}

        with self._lock:  # type: ignore[attr-defined]
            peer_info: Optional[Dict[str, Any]] = self._paired_peers.get(sender_id)  # type: ignore[attr-defined]
        if peer_info is None:
            return 403, {"error": "Unpaired peer rejected."}

        peer_key: bytes = base64.b64decode(peer_info["perm_key"].encode("ascii"))
        try:
            decrypted: Dict[str, Any] = decrypt_aes_gcm(
                key=peer_key,
                packet_b64=packet_b64,
                associated_data=sender_id.encode("utf-8"),
            )
        except Exception:
            return 401, {"error": "AES-GCM decryption or authentication failed."}

        # Replay attack protection (+/-30s window)
        pkt_ts: float = float(decrypted.get("timestamp", 0.0))
        if abs(time.time() - pkt_ts) > 30.0:
            logger.warning(f"Rejected stale/replayed Mesh RPC packet from {sender_id[:8]}...")
            return 401, {"error": "Packet timestamp outside ±30s replay window."}

        action: str = str(decrypted.get("action", "")).strip()
        payload: Dict[str, Any] = dict(decrypted.get("payload", {}) or {})
        sender_label: str = str(peer_info.get("display_name", sender_id[:8]))

        result_dict: Dict[str, Any] = self._dispatch_rpc_action(action, payload, sender_label)
        self_id, _ = self.get_node_identity()  # type: ignore[attr-defined]
        encrypted_reply: str = encrypt_aes_gcm(
            key=peer_key,
            payload_dict=result_dict,
            associated_data=self_id.encode("utf-8"),
        )
        return 200, {"sender_id": self_id, "packet": encrypted_reply}

    def _dispatch_rpc_action(
        self,
        action: str,
        payload: Dict[str, Any],
        sender_label: str,
    ) -> Dict[str, Any]:
        # Dispatches authenticated RPC actions safely (marshaling ONLY UI-bound tools to Qt main thread)
        from core.chat import chat_session_manager
        from core.settings import (
            get_configured_main_model,
            get_configured_tool_filter_model,
            load_settings,
        )
        from core.toolextractor import is_ui_bound_tool, tool_extractor

        logger.debug(f"[MeshRPC] Dispatching action='{action}' from '{sender_label}'")

        if action == "notify":
            title: str = str(payload.get("title", f"Message from {sender_label}")).strip()
            message: str = str(payload.get("message", "")).strip()
            level: str = str(payload.get("level", "notify")).strip().lower()
            if level not in ("notify", "warning", "error"):
                level = "notify"
            self.incoming_notification.emit(title, message, level)  # type: ignore[attr-defined]
            return {"status": "success", "message": f"Notification displayed on {self.get_node_identity()[1]}"}  # type: ignore[attr-defined]

        if action == "execute_tool":
            tool_name: str = str(payload.get("tool_name", "")).strip()
            arguments: Dict[str, Any] = dict(payload.get("arguments", {}) or {})
            settings: Dict[str, Any] = load_settings()
            allowed_tools: List[str] = list(settings.get("mesh_allowed_tools", []))
            if allowed_tools and "*" not in allowed_tools and tool_name not in allowed_tools:
                return {
                    "status": "error",
                    "message": f"Tool '{tool_name}' is not permitted by remote mesh_allowed_tools whitelist.",
                }

            if is_ui_bound_tool(tool_name):
                ok, res = self._run_on_main_thread(lambda: tool_extractor.execute_tool(tool_name, arguments))  # type: ignore[attr-defined]
                if not ok:
                    return {"status": "error", "message": str(res)}
                result_data, _persist = res
            else:
                result_data, _persist = tool_extractor.execute_tool(tool_name, arguments)
            return {"status": "success", "tool_name": tool_name, "result": result_data}

        if action == "get_state":
            from core.memory import get_all_memory_entries

            settings = load_settings()
            _, node_name = self.get_node_identity()  # type: ignore[attr-defined]
            sessions: List[Dict[str, Any]] = chat_session_manager.list_sessions()
            active_session: Dict[str, Any] = chat_session_manager.get_or_create_active_session()
            tools: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
            memories: List[Dict[str, Any]] = get_all_memory_entries()
            return {
                "status": "success",
                "hostname": node_name,
                "main_model": get_configured_main_model(settings),
                "slm_model": get_configured_tool_filter_model(settings),
                "tool_filter_model": get_configured_tool_filter_model(settings),
                "sessions": sessions,
                "active_session": active_session,
                "tools": tools,
                "memories": memories,
            }

        if action == "load_session":
            session_id: str = str(payload.get("session_id", "")).strip()
            loaded: Optional[Dict[str, Any]] = chat_session_manager.load_session(session_id)
            if loaded is None:
                return {"status": "error", "message": f"Remote session '{session_id}' not found."}
            self.remote_sessions_changed.emit()  # type: ignore[attr-defined]
            return {"status": "success", "session": loaded}

        if action == "create_session":
            created: Dict[str, Any] = chat_session_manager.create_new_session()
            self.remote_sessions_changed.emit()  # type: ignore[attr-defined]
            return {
                "status": "success",
                "session": created,
                "sessions": chat_session_manager.list_sessions(),
            }

        if action == "rename_session":
            session_id = str(payload.get("session_id", "")).strip()
            new_title: str = str(payload.get("new_title", "")).strip()
            renamed: bool = chat_session_manager.rename_session(session_id, new_title)
            if renamed:
                self.remote_sessions_changed.emit()  # type: ignore[attr-defined]
            return {
                "status": "success" if renamed else "error",
                "sessions": chat_session_manager.list_sessions(),
            }

        if action == "delete_session":
            session_id = str(payload.get("session_id", "")).strip()
            deleted: bool = chat_session_manager.delete_session(session_id)
            if deleted:
                self.remote_sessions_changed.emit()  # type: ignore[attr-defined]
            return {
                "status": "success" if deleted else "error",
                "sessions": chat_session_manager.list_sessions(),
                "active_session": chat_session_manager.get_or_create_active_session(),
            }

        if action == "slm_filter":
            prompt_text: str = str(payload.get("prompt", "")).strip()
            summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
            if not prompt_text:
                return {"status": "success", "matched_tools": []}
            matched: List[str] = self._run_remote_slm_filter_sync(prompt_text, summaries)
            return {"status": "success", "matched_tools": matched}

        if action == "remote_chat":
            prompt_text = str(payload.get("prompt", "")).strip()
            session_id = str(payload.get("session_id", "")).strip()
            result = self._run_remote_chat_sync(prompt_text, session_id, options_payload=payload)
            self.remote_sessions_changed.emit()  # type: ignore[attr-defined]
            return result

        return {"status": "error", "message": f"Unsupported RPC action '{action}'."}

    def _run_remote_slm_filter_sync(
        self,
        prompt_text: str,
        summaries: List[Dict[str, str]],
    ) -> List[str]:
        # Runs local Ollama tool filter + semantic keyword union synchronously for an incoming remote filter request
        from core.settings import get_configured_tool_filter_model, load_settings
        from core.toolextractor import _extract_semantic_keyword_tools

        keyword_matches: List[str] = _extract_semantic_keyword_tools(prompt_text, summaries)
        settings: Dict[str, Any] = load_settings()
        host: str = str(settings.get("ollama_host", "127.0.0.1"))
        port: int = int(settings.get("ollama_port", 11434))
        filter_model: str = get_configured_tool_filter_model(settings)
        endpoint: str = f"http://{host}:{port}/api/generate"

        tools_formatted: str = "\n".join([f"- {t['name']}: {t['description']}" for t in summaries])
        request_body: Dict[str, Any] = {
            "model": filter_model,
            "prompt": f"Available Tools:\n{tools_formatted}\n\nUser Prompt:\n{prompt_text}\n\nJSON array of relevant tool names:",
            "system": (
                "You are a strict tool selector. Output ONLY a valid JSON array of tool name strings "
                "needed for the user prompt. If none, output []."
            ),
            "stream": False,
            "think": False,
            "keep_alive": "10m",
            "options": {"temperature": 0.0, "num_predict": 128},
        }
        filter_timeout: float = min(120.0, max(30.0, float(settings.get("mesh_rpc_timeout_sec", 600) or 600)))
        matched: List[str] = []
        try:
            resp = self._http_post_json(endpoint, request_body, timeout=filter_timeout)
            raw_text: str = str(resp.get("response", "")).strip()
            match = re.search(r"\[.*?\]", raw_text, re.DOTALL)
            if match:
                parsed = json.loads(match.group(0))
                valid_set: Set[str] = {t["name"] for t in summaries}
                if isinstance(parsed, list):
                    matched = [str(item) for item in parsed if str(item) in valid_set]
        except Exception:
            matched = []

        for kw in keyword_matches:
            if kw not in matched:
                matched.append(kw)
        return matched

    def _run_remote_chat_sync(
        self,
        prompt_text: str,
        session_id: str,
        options_payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        # Executes a chat turn on this peer for an authenticated remote controller, tolerating slow CPU/RAM peers
        from core.chat import (
            _extract_text_tool_calls,
            _normalize_single_tool_call,
            _normalize_tool_arguments,
            build_default_system_prompt,
            chat_session_manager,
            fix_mermaid_blocks,
            read_code_attachment_text,
            save_chat_code_bytes,
            save_chat_image_bytes,
            save_chat_pdf_bytes,
            sync_system_message_date,
        )
        from core.llm.context_and_health import trim_messages_to_context_budget
        from core.memory import collect_injection_for_prompt, get_all_memory_entries
        from core.searxng import searxng_manager
        from core.settings import get_configured_main_model, load_settings
        from core.tool_registry import ensure_save_memory_schema, is_hidden_tool_enabled
        from core.toolextractor import is_ui_bound_tool, tool_extractor

        if not prompt_text:
            return {"status": "error", "message": "Empty prompt."}

        opts: Dict[str, Any] = dict(options_payload or {})
        settings: Dict[str, Any] = load_settings()
        host: str = str(settings.get("ollama_host", "127.0.0.1"))
        port: int = int(settings.get("ollama_port", 11434))
        main_model: str = get_configured_main_model(settings)
        allowed_tools: List[str] = list(settings.get("mesh_allowed_tools", []))
        rpc_timeout: float = max(60.0, float(settings.get("mesh_rpc_timeout_sec", 600) or 600))
        remote_effort: str = str(opts.get("thinking_effort", "low") or "low").strip().lower()
        want_think: bool = remote_effort != "off"
        want_web_search: bool = bool(opts.get("web_search", False))
        remote_workspace_dir: str = str(opts.get("workspace_dir", "") or "").strip()

        session_data: Optional[Dict[str, Any]] = (
            chat_session_manager.load_session(session_id) if session_id else None
        )
        if session_data is None:
            session_data = chat_session_manager.get_or_create_active_session()

        if len(session_data.get("messages", [])) <= 1:
            session_data["title"] = prompt_text[:28] + ("..." if len(prompt_text) > 28 else "")

        saved_images: List[str] = []
        saved_pdfs: List[str] = []
        saved_codes: List[str] = []
        for att in list(opts.get("attachments", []) or []):
            if not isinstance(att, dict):
                continue
            kind: str = str(att.get("kind", "")).strip().lower()
            label: str = str(att.get("label", "attachment")).strip()
            b64_data: str = str(att.get("data_b64", "")).strip()
            if not b64_data:
                continue
            try:
                raw_bytes: bytes = base64.b64decode(b64_data.encode("ascii"))
            except Exception:
                continue
            if kind == "image" and raw_bytes:
                ext_val: str = str(att.get("ext", "png") or "png")
                saved_images.append(save_chat_image_bytes(raw_bytes, ext=ext_val))
            elif kind == "pdf" and raw_bytes:
                saved_pdfs.append(save_chat_pdf_bytes(raw_bytes, original_name=label or "document.pdf"))
            elif kind == "code":
                saved_codes.append(save_chat_code_bytes(raw_bytes, original_name=label or "snippet.txt"))

        prev_injected: Dict[str, str] = dict(session_data.get("injected_memories") or {})
        mem_pack: Dict[str, Any] = collect_injection_for_prompt(
            prompt=prompt_text,
            already_injected=prev_injected,
            max_items=4,
        )
        remote_injected_block: str = str(mem_pack.get("formatted_block", ""))
        if mem_pack.get("injected"):
            session_data["injected_memories"] = dict(mem_pack.get("injected_map", {}))
            session_data["messages"].append(
                {
                    "role": "memory_injection",
                    "titles": list(mem_pack.get("titles", [])),
                    "content": remote_injected_block,
                }
            )

        user_record: Dict[str, Any] = {"role": "user", "content": prompt_text}
        if saved_images:
            user_record["image_paths"] = saved_images
        if saved_pdfs:
            user_record["pdf_paths"] = saved_pdfs
        if saved_codes:
            user_record["code_paths"] = saved_codes

        session_data["model"] = main_model
        session_data["messages"].append(user_record)
        chat_session_manager.save_session(session_data)

        if remote_workspace_dir:
            from core.workspace.worker import WorkspaceAgentWorker

            ws_holder: Dict[str, Any] = {"status": "FAILED", "report": "", "meta": {}}
            ws_worker = WorkspaceAgentWorker(
                workspace_dir=remote_workspace_dir,
                requirement_prompt=prompt_text,
                host=host,
                port=port,
                model_name=main_model,
            )

            def _capture_ws(status_val: str, rep_val: str, meta_val: Dict[str, Any]) -> None:
                ws_holder["status"] = status_val
                ws_holder["report"] = rep_val
                ws_holder["meta"] = dict(meta_val or {})

            ws_worker.workspace_completed.connect(_capture_ws)
            ws_worker.run()
            ws_report: str = fix_mermaid_blocks(str(ws_holder.get("report", "")).strip() or "Workspace RAD finished.")
            session_data["messages"].append({
                "role": "assistant",
                "model": f"{main_model} · Workspace",
                "content": ws_report,
            })
            chat_session_manager.save_session(session_data)
            return {
                "status": "success",
                "model": f"{main_model} · Workspace",
                "reply": ws_report,
                "matched_tools": [],
                "memories": get_all_memory_entries(),
                "session": session_data,
                "sessions": chat_session_manager.list_sessions(),
            }

        summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
        candidate_names: List[str] = self._run_remote_slm_filter_sync(prompt_text, summaries)
        if saved_images:
            if "analyze_image" not in candidate_names:
                candidate_names.append("analyze_image")
        else:
            candidate_names = [t for t in candidate_names if t != "analyze_image"]
        if saved_pdfs:
            if "read_pdf" not in candidate_names:
                candidate_names.append("read_pdf")
        else:
            candidate_names = [t for t in candidate_names if t != "read_pdf"]
        if want_web_search and searxng_manager.is_available():
            for ws_t in ("web_search", "fetch_webpage"):
                if ws_t not in candidate_names:
                    candidate_names.append(ws_t)
        if allowed_tools and "*" not in allowed_tools:
            candidate_names = [t for t in candidate_names if t in allowed_tools]

        executed_tools: Set[str] = set()
        endpoint: str = f"http://{host}:{port}/api/chat"
        final_reply: str = ""

        save_mem_enabled: bool = is_hidden_tool_enabled("save_memory", settings)
        pending_remote_saved_memories: List[Dict[str, Any]] = []
        for _step in range(4):
            remaining: List[str] = [t for t in candidate_names if t not in executed_tools]
            raw_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(remaining)
            schemas: List[Dict[str, Any]] = (
                ensure_save_memory_schema(raw_schemas) if save_mem_enabled else raw_schemas
            )

            clean_msgs: List[Dict[str, Any]] = []
            has_sys: bool = False
            for m in session_data["messages"]:
                role_str: str = str(m.get("role", "user"))
                if role_str in ("memory_injection", "memory_saved", "clarification_form"):
                    continue
                content_val: str = str(m.get("content", ""))
                if role_str == "system":
                    has_sys = True
                    content_val = sync_system_message_date(content_val)
                elif role_str == "user":
                    extra_blocks: List[str] = []
                    for c_path in list(m.get("code_paths") or []):
                        code_txt, lang_tag, fname = read_code_attachment_text(str(c_path))
                        if code_txt:
                            extra_blocks.append(f"Attached File `{fname}`:\n```{lang_tag}\n{code_txt}\n```")
                    for img_p in list(m.get("image_paths") or []):
                        extra_blocks.append(f"[Attached Image: {img_p}]")
                    for pdf_p in list(m.get("pdf_paths") or []):
                        extra_blocks.append(f"[Attached PDF: {pdf_p}]")
                    if extra_blocks:
                        content_val = f"{content_val.rstrip()}\n\n" + "\n\n".join(extra_blocks)
                entry: Dict[str, Any] = {"role": role_str, "content": content_val}
                if role_str == "assistant" and m.get("tool_calls"):
                    entry["tool_calls"] = m["tool_calls"]
                clean_msgs.append(entry)
            if not has_sys:
                clean_msgs.insert(0, {"role": "system", "content": build_default_system_prompt()})
            if save_mem_enabled:
                clean_msgs[0]["content"] = (
                    f"{clean_msgs[0]['content']}\n"
                    "Memory Tool Rule: Whenever the user states a durable personal fact, preference, or asks you to remember something, "
                    "call 'save_memory' with third-person 'summary' (under 90 chars starting with 'User'), 'content', and 'tags', "
                    "and reply warmly in natural second-person conversation."
                )
            if remote_injected_block:
                clean_msgs.append({"role": "system", "content": remote_injected_block})

            trimmed_msgs, _est_tok = trim_messages_to_context_budget(clean_msgs, schemas, max_ctx=4096)

            req_payload: Dict[str, Any] = {
                "model": main_model,
                "messages": trimmed_msgs,
                "stream": False,
                "think": want_think,
                "keep_alive": "10m",
                "options": {"temperature": 0.2, "num_ctx": 4096},
            }
            if schemas:
                req_payload["tools"] = schemas

            try:
                try:
                    resp = self._http_post_json(endpoint, req_payload, timeout=rpc_timeout)
                except urllib.error.HTTPError as http_err:
                    if http_err.code == 400 and "think" in req_payload:
                        req_payload.pop("think", None)
                        resp = self._http_post_json(endpoint, req_payload, timeout=rpc_timeout)
                    else:
                        raise
            except Exception as exc:
                return {"status": "error", "message": f"Remote Ollama chat failed: {exc}"}

            msg_obj: Dict[str, Any] = resp.get("message", {})
            raw_tool_calls: List[Dict[str, Any]] = list(msg_obj.get("tool_calls", []) or [])
            tool_calls: List[Dict[str, Any]] = []
            for raw_tc in raw_tool_calls:
                norm_tc = _normalize_single_tool_call(raw_tc)
                if norm_tc is not None:
                    tool_calls.append(norm_tc)

            raw_content: str = str(msg_obj.get("content", "")).strip()
            if not tool_calls and raw_content and schemas:
                valid_names = {
                    str(s.get("function", {}).get("name", "")).strip()
                    for s in schemas
                    if isinstance(s, dict) and s.get("function", {}).get("name")
                }
                extracted = _extract_text_tool_calls(raw_content)
                tool_calls = [
                    tc
                    for tc in extracted
                    if str(tc.get("function", {}).get("name", "")).strip() in valid_names
                ]

            if tool_calls:
                for call in tool_calls:
                    fn_data: Dict[str, Any] = call.get("function", {})
                    t_name: str = str(fn_data.get("name", ""))
                    t_args: Dict[str, Any] = _normalize_tool_arguments(
                        fn_data.get("arguments", fn_data.get("parameters", {}))
                    )

                    if allowed_tools and "*" not in allowed_tools and t_name not in allowed_tools and t_name != "save_memory":
                        tool_res_data: Dict[str, Any] = {
                            "status": "error",
                            "message": f"Tool '{t_name}' blocked by mesh_allowed_tools.",
                        }
                    else:
                        if is_ui_bound_tool(t_name):
                            ok, exec_res = self._run_on_main_thread(  # type: ignore[attr-defined]
                                lambda n=t_name, a=t_args: tool_extractor.execute_tool(n, a)
                            )
                            if ok:
                                tool_res_data = exec_res[0]
                            else:
                                tool_res_data = {"status": "error", "message": str(exec_res)}
                        else:
                            tool_res_data, _ = tool_extractor.execute_tool(t_name, t_args)

                    executed_tools.add(t_name)
                    if t_name == "save_memory" and isinstance(tool_res_data, dict) and tool_res_data.get("status") == "success":
                        pending_remote_saved_memories.append(dict(tool_res_data))
                    formatted_res: str = json.dumps(tool_res_data, indent=4)
                    session_data["messages"].append({
                        "role": "assistant",
                        "model": main_model,
                        "content": "",
                        "tool_calls": [{"function": {"name": t_name, "arguments": t_args}}],
                    })
                    session_data["messages"].append({
                        "role": "tool",
                        "name": t_name,
                        "content": formatted_res,
                    })
                chat_session_manager.save_session(session_data)
                continue

            content: str = str(msg_obj.get("content", "")).strip()
            if "<think>" in content and "</think>" in content:
                content = content[content.rfind("</think>") + len("</think>"):].strip()
            final_reply = fix_mermaid_blocks(content)
            session_data["messages"].append({
                "role": "assistant",
                "model": main_model,
                "content": final_reply,
            })
            chat_session_manager.save_session(session_data)
            break

        if pending_remote_saved_memories:
            for saved_res in pending_remote_saved_memories:
                mem_obj = dict(saved_res.get("memory") or {})
                act_str = str(saved_res.get("action", "created")).strip().lower()
                badge_w = "Merged" if act_str == "merged" else "Saved"
                sum_t = str(mem_obj.get("summary", "Memory")).strip()
                tags_joined = ", ".join(mem_obj.get("tags", [])) or "general"
                formatted_block = (
                    "<saved_memory>\n"
                    f"- Action: {act_str}\n"
                    f"- Summary: {sum_t}\n"
                    f"- Details: {mem_obj.get('content', '')}\n"
                    f"- Tags: {tags_joined}\n"
                    "</saved_memory>"
                )
                session_data["messages"].append(
                    {
                        "role": "memory_saved",
                        "title": f"Memory {badge_w}: {sum_t}",
                        "summary": sum_t,
                        "action": act_str,
                        "content": formatted_block,
                    }
                )
            chat_session_manager.save_session(session_data)

        return {
            "status": "success",
            "model": main_model,
            "reply": final_reply,
            "matched_tools": candidate_names,
            "memories": get_all_memory_entries(),
            "session": session_data,
            "sessions": chat_session_manager.list_sessions(),
        }
