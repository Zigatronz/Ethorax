import json
import re
from typing import Any, Dict, List, Optional
from core.logger import get_logger
from core.settings import load_constants


def extract_tool_call(response_text: str) -> Optional[Dict[str, Any]]:
    # Attempts to parse structured tool call output from model text
    logger = get_logger()
    if not response_text:
        return None

    # Priority 1: Match standard JSON block inside ```json ``` code fences
    json_block_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", response_text, re.DOTALL)
    if json_block_match:
        try:
            data = json.loads(json_block_match.group(1))
            if "tool" in data or "name" in data:
                logger.debug(f"Extracted tool call: {data}")
                return data
        except json.JSONDecodeError:
            pass

    # Priority 2: Direct raw JSON string matching
    raw_json_match = re.search(r"\{.*\}", response_text, re.DOTALL)
    if raw_json_match:
        try:
            data = json.loads(raw_json_match.group(0))
            if "tool" in data or "name" in data:
                logger.debug(f"Extracted tool call: {data}")
                return data
        except json.JSONDecodeError:
            pass

    logger.debug(f"No tool call found in response.")
    return None

