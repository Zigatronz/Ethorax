from __future__ import annotations
import io
import re
from typing import Any, Dict, List, Optional, Tuple
import requests
from PIL import Image

from .logger import get_logger
from .settings import get_settings

logger = get_logger(__name__)

_AUTHORITATIVE_MUSIC_DOMAINS: Tuple[str, ...] = (
    "musicbrainz.org",
    "discogs.com",
    "wikipedia.org",
    "genius.com",
    "last.fm",
    "allmusic.com",
    "open.spotify.com",
    "music.apple.com",
)


def _clean_search_seed(raw: str) -> str:
    from .slm_work import parse_input_hints

    hints = parse_input_hints(raw)
    return hints["clean_query"] or str(raw or "").strip()


def _result_relevance_score(
    item: Dict[str, str],
    expected_artist: str = "",
    expected_title: str = "",
) -> float:
    from .slm_work import _normalize_match_text, _tokenize_match_words

    haystack_raw = f"{item.get('title', '')} {item.get('content', '')} {item.get('url', '')}"
    hay_norm = _normalize_match_text(haystack_raw)
    if not hay_norm:
        return 0.0
    hay_tokens = set(_tokenize_match_words(hay_norm))

    artist_norm = _normalize_match_text(expected_artist)
    title_norm = _normalize_match_text(expected_title)

    # When an explicit artist is known, require the result to actually reference that artist
    artist_score = 1.0
    if artist_norm:
        artist_tokens = [t for t in _tokenize_match_words(artist_norm) if len(t) >= 2]
        if artist_norm in hay_norm:
            artist_score = 1.0
        elif artist_tokens:
            hits = sum(1 for t in artist_tokens if t in hay_tokens)
            artist_score = hits / len(artist_tokens)
        else:
            artist_score = 0.0
        if artist_score < 0.5:
            return 0.0

    title_score = 1.0
    if title_norm:
        title_tokens = list(dict.fromkeys(_tokenize_match_words(title_norm)))
        if title_norm in hay_norm:
            title_score = 1.0
        elif title_tokens:
            hits = sum(1 for t in title_tokens if t in hay_tokens)
            title_score = hits / len(title_tokens)
        else:
            title_score = 0.0
        if title_score < 0.4:
            return 0.0

    return round((artist_score * 0.6) + (title_score * 0.4), 4)


class SearXNG:
    # Uses Ethorax core tools (web_search, fetch_webpage, search_web_images) & searxng_manager
    def __init__(self, settings: Optional[Dict[str, Any]] = None) -> None:
        self.settings: Dict[str, Any] = settings if settings else get_settings()
        cfg: Dict[str, Any] = self.settings.get("searxng", {})
        self.base_url: str = str(cfg.get("base_url", "") or "").strip().rstrip("/")
        self.enabled: bool = bool(cfg.get("enabled", False))
        self.timeout: int = int(cfg.get("timeout", 10))
        self.max_results: int = int(cfg.get("max_results", 6))
        self.categories: str = str(cfg.get("categories", "general"))
        self.is_ready: bool = self.check_available()

    def _get_core_manager(self) -> Any:
        try:
            from core.searxng import searxng_manager

            return searxng_manager
        except Exception:
            return None

    def _run_ethorax_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from core.tools.registry import tool_registry

            result, _ = tool_registry.execute(tool_name, arguments)
            if isinstance(result, dict):
                return result
        except Exception as exc:
            logger.debug(f"Ethorax tool '{tool_name}' execution error: {exc}")
        return {"status": "error", "message": f"Tool '{tool_name}' unavailable."}

    def check_available(self) -> bool:
        core_mgr = self._get_core_manager()
        if core_mgr is not None and core_mgr.is_available():
            active_url: str = str(core_mgr.get_active_url() or "").strip().rstrip("/")
            if active_url:
                self.base_url = active_url
                self.enabled = True
                return True
        return False

    def search_metadata_targeted(
        self,
        queries: List[str],
        max_results: Optional[int] = None,
        fetch_top_authoritative: bool = True,
        expected_artist: str = "",
        expected_title: str = "",
    ) -> List[Dict[str, str]]:
        # Executes targeted search queries via Ethorax web_search and filters out off-topic / drifted results
        if not self.check_available() or not queries:
            return []

        limit: int = max_results or self.max_results
        seen_urls: set[str] = set()
        merged: List[Dict[str, str]] = []

        for raw_q in queries:
            q_clean = str(raw_q or "").strip()
            if not q_clean:
                continue
            res = self._run_ethorax_tool(
                "web_search",
                {"query": q_clean, "max_results": limit, "categories": self.categories},
            )
            if res.get("status") != "success":
                continue
            for item in list(res.get("results", []) or []):
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "").strip()
                title = str(item.get("title") or "").strip()
                snippet = str(item.get("snippet") or item.get("content") or "").strip()
                if not (title or snippet) or (url and url in seen_urls):
                    continue
                candidate = {"title": title[:220], "content": snippet[:420], "url": url}
                if expected_artist or expected_title:
                    rel = _result_relevance_score(
                        candidate,
                        expected_artist=expected_artist,
                        expected_title=expected_title,
                    )
                    if rel <= 0.0:
                        continue
                    candidate["_rel"] = str(rel)
                if url:
                    seen_urls.add(url)
                merged.append(candidate)

        merged.sort(
            key=lambda r: (
                0 if any(dom in r.get("url", "").lower() for dom in _AUTHORITATIVE_MUSIC_DOMAINS) else 1,
                -float(r.get("_rel", "1.0")),
            )
        )
        top_results = [{k: v for k, v in r.items() if k != "_rel"} for r in merged[: max(limit, 6)]]

        if fetch_top_authoritative:
            for item in top_results[:2]:
                u = item.get("url", "")
                if any(dom in u.lower() for dom in _AUTHORITATIVE_MUSIC_DOMAINS):
                    page_res = self._run_ethorax_tool("fetch_webpage", {"url": u, "max_chars": 1500})
                    if page_res.get("status") == "success":
                        md = str(page_res.get("content") or page_res.get("markdown") or "").strip()
                        if md:
                            item["content"] = f"{item['content']}\nExcerpt: {md[:950]}".strip()
                            break

        self.is_ready = True
        return top_results

    def search_metadata(
        self,
        query: str,
        max_results: Optional[int] = None,
        expected_artist: str = "",
        expected_title: str = "",
    ) -> List[Dict[str, str]]:
        # Multi-query search using Ethorax web_search + strict artist/title relevance filtering
        if not self.check_available() or not query or not query.strip():
            return []

        from .slm_work import parse_input_hints

        limit: int = max_results or self.max_results
        hints = parse_input_hints(query)
        exp_artist = (expected_artist or hints["artist"] or "").strip()
        exp_title = (expected_title or hints["title"] or "").strip()
        seed: str = hints["clean_query"] or _clean_search_seed(query)

        if exp_artist and exp_title:
            queries: List[str] = [
                f'"{exp_artist}" "{exp_title}" song album genre year',
                f'"{exp_artist}" {exp_title} musicbrainz OR discogs OR wikipedia OR genius',
            ]
        else:
            queries = [
                f'"{seed}" song artist album genre release year',
                f"{seed} musicbrainz OR wikipedia OR discogs OR genius",
            ]

        top_results = self.search_metadata_targeted(
            queries=queries,
            max_results=limit,
            fetch_top_authoritative=True,
            expected_artist=exp_artist,
            expected_title=exp_title,
        )
        logger.info(f"Ethorax web_search returned {len(top_results)} verified metadata result(s) for: {seed}")
        return top_results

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
        # Uses Ethorax search_web_images / searxng_manager to locate verified album artwork
        if not self.check_available() or not query or not query.strip():
            return None

        seed: str = _clean_search_seed(query)
        limit: int = max_results or 4

        img_res = self._run_ethorax_tool(
            "search_web_images",
            {"query": f"{seed} official album cover art", "max_results": limit},
        )
        if img_res.get("status") == "success":
            for item in list(img_res.get("results", []) or []):
                if not isinstance(item, dict):
                    continue
                img_url = str(item.get("image_url") or item.get("img_src") or "").strip()
                if img_url:
                    ok, w, h = self._validate_image_url(img_url)
                    if ok and w >= 200 and h >= 200:
                        logger.info(f"Ethorax search_web_images selected thumbnail ({w}x{h}): {img_url}")
                        return img_url
                img_path = str(item.get("image_path") or "").strip()
                if img_path:
                    return img_path

        return None
