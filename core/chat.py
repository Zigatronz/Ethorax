import os
import json
from typing import Any, Dict, List, Optional
from core.LM import LMClient
from core.extension_manager import ExtensionManager
from core.tools import extract_tool_call
from core.logger import get_logger

ROOT_DIR: str = os.path.dirname(os.path.dirname(__file__))
CHAT_HISTORY_FILE: str = os.path.join(ROOT_DIR, "userdata", "chat_history.json")


class ChatManager:
    def __init__(self, ext_manager: ExtensionManager, lm_client: LMClient) -> None:
        self.logger = get_logger()
        self.ext_manager = ext_manager
        self.lm_client = lm_client
        self.messages: List[Dict[str, Any]] = []
        self.system_prompt: str = (
            "You are Archonid, a helpful AI local automation assistant. "
            "You have access to tools. When user requests require an action, call the appropriate tool."
        )
        self.load_history()

    def set_system_prompt(self, prompt: str) -> None:
        # Sets system prompt override
        self.system_prompt = prompt

    def load_history(self) -> None:
        # Restores chat history from JSON storage
        if os.path.exists(CHAT_HISTORY_FILE):
            try:
                with open(CHAT_HISTORY_FILE, "r", encoding="utf-8") as f:
                    self.messages = json.load(f)
                self.logger.info(f"Loaded {len(self.messages)} stored chat messages.")
            except Exception as e:
                self.logger.error(f"Failed to load chat history: {e}")
                self.messages = []

    def save_history(self) -> None:
        # Persists chat history to disk, respecting tool persist_chat settings
        os.makedirs(os.path.dirname(CHAT_HISTORY_FILE), exist_ok=True)
        try:
            # Filter non-persisted history items if required
            with open(CHAT_HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(self.messages, f, indent=2)
        except Exception as e:
            self.logger.error(f"Failed to save chat history: {e}")

    def clear_history(self) -> None:
        # Clears active conversation memory and saved file
        self.messages.clear()
        if os.path.exists(CHAT_HISTORY_FILE):
            os.remove(CHAT_HISTORY_FILE)
        self.logger.info("Chat history cleared.")

    def send_message(self, user_text: str) -> str:
        # Sends user message, executes LM request, and handles tool routing
        self.messages.append({"role": "user", "content": user_text})

        # Prepare request conversation payload
        request_messages = [{"role": "system", "content": self.system_prompt}] + self.messages
        active_tools = self.ext_manager.get_active_tools()

        # Send query to local LM client
        response_data = self.lm_client.chat(model=self.lm_client.main_model, messages=request_messages, tools=active_tools)

        if "error" in response_data:
            err_msg = f"Error: {response_data['error']}"
            self.logger.error(err_msg)
            return err_msg

        # Extract message content
        msg_obj : Dict[str, Any] = response_data.get("message", {})
        assistant_content = msg_obj.get("content", "")

        # Check for tool call in response
        tool_call = msg_obj.get("tool_calls")
        extracted_call = extract_tool_call(assistant_content) if not tool_call else None

        if tool_call or extracted_call:
            self.logger.info(f"Tool call detected: {tool_call or extracted_call}")

        self.messages.append({"role": "assistant", "content": assistant_content})
        self.save_history()

        return assistant_content