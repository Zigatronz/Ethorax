import requests
from typing import Any, Dict, List, Optional
from core.settings import load_settings
from core.logger import get_logger


class LMClient:
    def __init__(self) -> None:
        self.logger = get_logger()
        self.reload_config()

    def reload_config(self) -> None:
        # Reloads network endpoints and settings from configuration
        settings = load_settings()
        self.ollama_url: str = settings.get("ollama_url", "http://localhost:11434").rstrip("/")
        
        self.main_model: str = settings.get("main_model", "phi4-mini")
        self.main_model_timeout: int = settings.get("timeout_seconds", 30)
        
        self.slm_model: str = settings.get("slm_model", "phi4-mini")
        self.slm_timeout: int = settings.get("timeout_seconds", 5)

    def check_health(self) -> bool:
        # Verifies connectivity to Ollama server endpoint
        try:
            response = requests.get(f"{self.ollama_url}/api/tags", timeout=5)
            if response.status_code == 200:
                models : List[str] = [m.get("name") for m in response.json().get("models", [])]
                if self.main_model not in models:
                    self.logger.warning(f"Main model '{self.main_model}' not found in Ollama server.")
                    return False
                elif self.slm_model not in models:
                    self.logger.warning(f"SLM model '{self.slm_model}' not found in Ollama server.")
                    return False
                else:
                    self.logger.info(f"Ollama server is ready.")
                    return True
            else:
                self.logger.warning(f"Ollama returned HTTP {response.status_code}.")
                return False
        except Exception as e:
            self.logger.error(f"Ollama health check failed: {e}")
            return False

    def chat(
        self,
        model: str,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        stream: bool = False
    ) -> Dict[str, Any]:
        # Dispatches chat request to Ollama HTTP API endpoint
        self.reload_config()
        endpoint = f"{self.ollama_url}/api/chat"
        
        if model not in [self.main_model, self.slm_model]:
            self.logger.error(f"Model '{model}' not found in Ollama server.")
            return {"error": f"Model '{model}' not found in Ollama server."}

        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": stream
        }

        if tools:
            payload["tools"] = tools

        try:
            response = requests.post(endpoint, json=payload, timeout=self.slm_timeout)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.Timeout:
            self.logger.error(f"Request to Ollama timed out after {self.slm_timeout}s.")
            return {"error": "Timeout occurred while communicating with SLM."}
        except Exception as e:
            self.logger.error(f"Error during SLM chat execution: {e}")
            return {"error": str(e)}