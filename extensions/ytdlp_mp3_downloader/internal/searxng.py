from __future__ import annotations
import io
from typing import Any, Dict, List, Optional, Tuple
import requests
from PIL import Image

from .logger import get_logger
from .settings import get_settings

logger = get_logger(__name__)


class SearXNG:
    def __init__(self, settings: Optional[Dict[str, Any]] = None) -> None:
        self.settings: Dict[str, Any] = settings if settings else get_settings()
        cfg: Dict[str, Any] = self.settings.get("searxng", {})
        self.base_url: str = str(cfg.get("base_url", "") or "").strip().rstrip("/")
        self.enabled: bool = bool(cfg.get("enabled", False)) and bool(self.base_url)
        self.timeout: int = int(cfg.get("timeout", 10))
        self.max_results: int = int(cfg.get("max_results", 5))
        self.categories: str = str(cfg.get("categories", "general"))
        self.is_ready: bool = False

        if self.enabled:
            self.is_ready = self.check_available()

    def _get_core_manager(self) -> Any:
        try:
            from core.searxng import searxng_manager

            return searxng_manager
        except Exception:
            return None

    def check_available(self) -> bool:
        if not self.enabled or not self.base_url:
            return False

        core_mgr = self._get_core_manager()
        if core_mgr is not None and core_mgr.is_available():
            active_url: str = str(core_mgr.get_active_url() or "").strip().rstrip("/")
            if active_url:
                self.base_url = active_url
                logger.info(f"SearXNG is ready via Ethorax manager at {self.base_url}.")
                return True

        # Probe /config first (avoids /search 403 when format=json is restricted), then /search JSON
        try:
            cfg_resp = requests.get(
                f"{self.base_url}/config",
                timeout=min(self.timeout, 4),
                headers={"Accept": "application/json"},
            )
            if cfg_resp.status_code == 200:
                cfg_data = cfg_resp.json()
                if isinstance(cfg_data, dict) and {"categories", "engines"}.issubset(cfg_data.keys()):
                    logger.info(f"SearXNG is ready at {self.base_url}.")
                    return True
        except Exception as exc:
            logger.debug(f"SearXNG /config probe failed at {self.base_url}: {exc}")

        try:
            response = requests.get(
                f"{self.base_url}/search",
                params={"q": "music", "format": "json"},
                timeout=min(self.timeout, 4),
            )
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, dict) and "results" in data:
                    logger.info(f"SearXNG is ready at {self.base_url}.")
                    return True
            logger.warning(f"SearXNG check returned HTTP {response.status_code} at {self.base_url}.")
            return False
        except Exception as exc:
            logger.warning(f"SearXNG is not reachable at {self.base_url}: {exc}")
            return False

    def search_metadata(self, query: str, max_results: Optional[int] = None) -> List[Dict[str, str]]:
        # Queries SearXNG for factual music metadata context (artist, track, album, release year, genre)
        if not self.enabled or not self.base_url or not query or not query.strip():
            return []

        limit: int = max_results or self.max_results
        search_q: str = f"{query.strip()} song album genre release year"

        core_mgr = self._get_core_manager()
        if core_mgr is not None and core_mgr.is_available():
            try:
                core_res: Dict[str, Any] = core_mgr.search(
                    query=search_q,
                    categories=self.categories,
                    max_results=limit,
                    timeout=float(self.timeout),
                )
                if core_res.get("status") == "success":
                    cleaned_core: List[Dict[str, str]] = []
                    for item in list(core_res.get("results", []) or [])[:limit]:
                        if not isinstance(item, dict):
                            continue
                        title: str = str(item.get("title") or "").strip()
                        snippet: str = str(item.get("snippet") or item.get("content") or "").strip()
                        url: str = str(item.get("url") or "").strip()
                        if title or snippet:
                            cleaned_core.append(
                                {
                                    "title": title[:200],
                                    "content": snippet[:350],
                                    "url": url,
                                }
                            )
                    self.is_ready = True
                    logger.info(f"SearXNG returned {len(cleaned_core)} metadata results for query: {query}")
                    return cleaned_core
            except Exception as exc:
                logger.warning(f"Ethorax SearXNG manager search failed for '{query}': {exc}")

        params: Dict[str, str] = {
            "q": search_q,
            "format": "json",
            "categories": self.categories,
        }

        try:
            response = requests.get(
                f"{self.base_url}/search",
                params=params,
                timeout=self.timeout,
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            payload = response.json()
            raw_results = payload.get("results", []) if isinstance(payload, dict) else []

            cleaned: List[Dict[str, str]] = []
            for item in raw_results[:limit]:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                snippet = str(item.get("content") or "").strip()
                url = str(item.get("url") or "").strip()
                if title or snippet:
                    cleaned.append(
                        {
                            "title": title[:200],
                            "content": snippet[:350],
                            "url": url,
                        }
                    )

            self.is_ready = True
            logger.info(f"SearXNG returned {len(cleaned)} metadata results for query: {query}")
            return cleaned
        except Exception as exc:
            logger.warning(f"SearXNG metadata search failed for '{query}': {exc}")
            return []

    @staticmethod
    def format_context(results: List[Dict[str, str]]) -> str:
        if not results:
            return ""
        lines: List[str] = []
        for idx, item in enumerate(results, start=1):
            title: str = item.get("title", "")
            content: str = item.get("content", "")
            url: str = item.get("url", "")
            lines.append(f"{idx}. {title} | {content} ({url})")
        return "\n".join(lines)

    def _validate_image_url(self, url: str) -> Tuple[bool, int, int]:
        if not url or not (url.startswith("http://") or url.startswith("https://")):
            return False, 0, 0
        try:
            resp = requests.get(
                url,
                timeout=min(self.timeout, 8),
                headers={"User-Agent": "Mozilla/5.0"},
            )
            resp.raise_for_status()
            with Image.open(io.BytesIO(resp.content)) as img:
                width, height = img.size
                return True, width, height
        except Exception:
            return False, 0, 0

    def search_thumbnail(self, query: str, max_results: Optional[int] = None) -> Optional[str]:
        # Queries SearXNG image search to find a valid artwork/thumbnail URL when thumbnail is absent
        if not self.enabled or not self.base_url or not query or not query.strip():
            return None

        limit: int = max_results or max(self.max_results, 8)
        raw_results: List[Dict[str, Any]] = []

        core_mgr = self._get_core_manager()
        if core_mgr is not None and core_mgr.is_available():
            try:
                core_res: Dict[str, Any] = core_mgr.search(
                    query=f"{query.strip()} album cover",
                    categories="images",
                    max_results=limit,
                    timeout=float(self.timeout),
                )
                if core_res.get("status") == "success":
                    raw_results = list(core_res.get("results", []) or [])
            except Exception as exc:
                logger.debug(f"Ethorax SearXNG manager image search fallback: {exc}")

        if not raw_results:
            params: Dict[str, str] = {
                "q": f"{query.strip()} album cover",
                "format": "json",
                "categories": "images",
            }
            try:
                response = requests.get(
                    f"{self.base_url}/search",
                    params=params,
                    timeout=self.timeout,
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                payload = response.json()
                raw_results = payload.get("results", []) if isinstance(payload, dict) else []
            except Exception as exc:
                logger.warning(f"SearXNG image search failed for '{query}': {exc}")
                return None

        fallback_url: Optional[str] = None
        for item in raw_results[:limit]:
            if not isinstance(item, dict):
                continue
            for candidate_key in ("img_src", "thumbnail_src"):
                candidate_url: str = str(item.get(candidate_key) or "").strip()
                if not candidate_url:
                    continue
                ok, width, height = self._validate_image_url(candidate_url)
                if ok:
                    if width >= 200 and height >= 200:
                        logger.info(f"SearXNG image search selected thumbnail ({width}x{height}): {candidate_url}")
                        return candidate_url
                    if fallback_url is None:
                        fallback_url = candidate_url

        if fallback_url:
            logger.info(f"SearXNG image search selected fallback thumbnail: {fallback_url}")
        else:
            logger.warning(f"SearXNG image search found no valid thumbnail for: {query}")
        return fallback_url
