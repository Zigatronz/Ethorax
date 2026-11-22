from __future__ import annotations
from core.llm.attachments import (
    ATTACHMENTS_DIR,
    HISTORY_DIR,
    download_remote_image_to_attachments,
    extract_pdf_markdown,
    resolve_ethorax_path,
    save_chat_image_bytes,
    save_chat_pdf_bytes,
    to_ethorax_relative_path,
)
from core.llm.submodels import (
    encode_image_path_to_base64,
    generate_session_title_via_slm,
    run_vlm_image_analysis,
)
from core.llm.ollama_workers import (
    DEFAULT_SYSTEM_BASE_PROMPT,
    OllamaChatWorker,
    OllamaHealthCheckWorker,
    OllamaKeepAliveWorker,
    SessionRenameWorker,
    _extract_text_tool_calls,
    _normalize_single_tool_call,
    _normalize_tool_arguments,
    build_default_system_prompt,
    format_system_date_context,
    format_timestamped_user_message,
    sync_system_message_date,
    warm_up_both_models,
)
from core.llm.session_manager import (
    ChatSessionManager,
    chat_session_manager,
)

__all__ = [
    "ATTACHMENTS_DIR",
    "HISTORY_DIR",
    "DEFAULT_SYSTEM_BASE_PROMPT",
    "to_ethorax_relative_path",
    "resolve_ethorax_path",
    "save_chat_image_bytes",
    "save_chat_pdf_bytes",
    "download_remote_image_to_attachments",
    "extract_pdf_markdown",
    "encode_image_path_to_base64",
    "run_vlm_image_analysis",
    "generate_session_title_via_slm",
    "format_system_date_context",
    "build_default_system_prompt",
    "sync_system_message_date",
    "format_timestamped_user_message",
    "_normalize_tool_arguments",
    "_normalize_single_tool_call",
    "_extract_text_tool_calls",
    "OllamaKeepAliveWorker",
    "warm_up_both_models",
    "OllamaHealthCheckWorker",
    "OllamaChatWorker",
    "SessionRenameWorker",
    "ChatSessionManager",
    "chat_session_manager",
]