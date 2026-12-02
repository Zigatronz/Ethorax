from __future__ import annotations
import difflib
import json
import re
import inspect
import requests
from .logger import get_logger
from .settings import get_settings
from .metadata_struct import Metadata_SLM

logger = get_logger(__name__)

_NON_ARTIST_PREFIXES = {
    "nightcore",
    "daycore",
    "slowed",
    "sped up",
    "speed up",
    "lyrics",
    "lyric",
    "music",
    "audio",
    "official",
    "remix",
    "bass boosted",
    "8d audio",
    "ost",
    "soundtrack",
    "topic",
}

_CHANNEL_NOISE_WORDS = (
    "vevo",
    "topic",
    "records",
    "lyrics",
    "lyric",
    "channel",
    "promotion",
    "promo",
    "nation",
    "sounds",
    "nightcore",
    "daycore",
    "tv",
)

_REMIX_TAG_KEYWORDS_RE = re.compile(
    r"\b(?:"
    r"nightcore|daycore|slowed(?:\s*(?:\+|&|and)\s*reverb)?|reverb|sped\s*up|speed\s*up|"
    r"remix|rmx|bootleg|mashup|flip|rework|remaster(?:ed)?|edit|radio\s*edit|"
    r"extended(?:\s*mix)?|club\s*mix|vip(?:\s*mix)?|dub(?:\s*mix)?|"
    r"acoustic|unplugged|instrumental|karaoke|live|cover|bass\s*boosted|8d(?:\s*audio)?|"
    r"lo-?fi|hardstyle|eurobeat|mix|version|ver\.?"
    r")\b",
    flags=re.IGNORECASE,
)

_VIDEO_NOISE_PARENS_RE = re.compile(
    r"[\(\[\{【「『]\s*(?:"
    r"official\s+(?:music\s+)?(?:video|audio|lyric(?:s)?\s+video|visualizer|mv|m/v|hd\s+video)"
    r"|music\s+video|lyric(?:s)?\s+video|color\s+coded(?:\s+lyrics)?|han\s*/\s*rom\s*/\s*eng"
    r"|eng(?:lish)?\s+sub(?:s|titles)?|performance\s+video|dance\s+practice(?:\s+video)?"
    r"|special\s+clip|m\s*/\s*v|m\.v\.?|mv|visualizer|lyrics?|audio(?:\s+only)?"
    r"|explicit|clean\s+version|full\s+ver(?:sion)?\.?|hq|hd|uhd|4k|8k|1080p|720p|60fps|320kbps"
    r")[^\)\]\}】」』]*[\)\]\}】」』]",
    flags=re.IGNORECASE,
)

_FEAT_CLAUSE_RE = re.compile(
    r"(?:[\(\[\{]\s*)?\b(?:feat\.?|ft\.?|featuring)\b[^\)\]\}]+[\)\]\}]?",
    flags=re.IGNORECASE,
)


def _normalize_match_text(text: str | None) -> str:
    if not text:
        return ""
    low = str(text).lower()
    low = re.sub(r"[^\w\s]", " ", low, flags=re.UNICODE)
    low = low.replace("_", " ")
    return re.sub(r"\s+", " ", low).strip()


def _tokenize_match_words(text: str | None) -> list[str]:
    norm = _normalize_match_text(text)
    if not norm:
        return []
    return [tok for tok in norm.split(" ") if tok]


def _is_ascii_only(text: str) -> bool:
    return all(ord(ch) < 128 for ch in text)


def parse_input_hints(raw_input: str | None, uploader: str = "") -> dict[str, str]:
    # Deterministically extracts clean artist, title, remix/version, and lookup query from track inputs
    text = str(raw_input or "").strip()
    if not text:
        return {"artist": "", "title": "", "remix": "", "clean_query": ""}

    # 1. Strip pure video/resolution noise brackets
    working = _VIDEO_NOISE_PARENS_RE.sub(" ", text)
    working = re.sub(r"\s+", " ", working).strip(" -_|/:")

    # 2. Extract remix / speed / version tags from parentheses/brackets (e.g. "(Nightcore)", "(Ti-Mo Remix)")
    extracted_remixes: list[str] = []

    def _extract_remix_match(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        if inner and _REMIX_TAG_KEYWORDS_RE.search(inner):
            extracted_remixes.append(inner)
            return " "
        return match.group(0)

    working = re.sub(r"[\(\[\{【「『]\s*([^\)\]\}】」』]+?)\s*[\)\]\}】」』]", _extract_remix_match, working)
    working = re.sub(r"\s+", " ", working).strip(" -_|/:")

    # 3. Split on explicit dash separators ("Artist - Title")
    segments = [seg.strip() for seg in re.split(r"\s+[-–—]\s+", working) if seg.strip()]
    uploader_clean = _normalize_match_text(uploader)

    # Strip leading non-artist prefix tags like "Nightcore - ..."
    while len(segments) >= 2 and _normalize_match_text(segments[0]) in _NON_ARTIST_PREFIXES:
        prefix_val = segments.pop(0)
        if _REMIX_TAG_KEYWORDS_RE.search(prefix_val) and prefix_val not in extracted_remixes:
            extracted_remixes.append(prefix_val)

    # If 3+ segments and the first segment is the uploader channel name, drop the channel prefix
    if len(segments) >= 3 and uploader_clean and _normalize_match_text(segments[0]) == uploader_clean:
        segments.pop(0)

    hint_artist = ""
    hint_title = working

    if len(segments) >= 2:
        left_candidate = segments[0].strip()
        right_candidate = " - ".join(segments[1:]).strip()
        left_norm = _normalize_match_text(left_candidate)
        is_channel_uploader = bool(
            uploader_clean
            and left_norm == uploader_clean
            and any(w in left_norm for w in _CHANNEL_NOISE_WORDS)
        )
        if left_norm and left_norm not in _NON_ARTIST_PREFIXES and not is_channel_uploader:
            hint_artist = left_candidate
            hint_title = right_candidate
        else:
            hint_title = right_candidate

    remix_str = ", ".join(dict.fromkeys(r.strip() for r in extracted_remixes if r.strip()))
    clean_query = f"{hint_artist} - {hint_title}".strip(" -") if hint_artist else hint_title
    return {
        "artist": hint_artist,
        "title": hint_title,
        "remix": remix_str,
        "clean_query": clean_query or working or text,
    }


def _clean_remix_label(raw: str | None) -> str:
    if not raw:
        return ""
    s = str(raw).strip()
    while len(s) >= 2 and (
        (s[0] == "(" and s[-1] == ")")
        or (s[0] == "[" and s[-1] == "]")
        or (s[0] == "{" and s[-1] == "}")
        or (s[0] == "【" and s[-1] == "】")
        or (s[0] == "「" and s[-1] == "」")
        or (s[0] == "『" and s[-1] == "』")
    ):
        s = s[1:-1].strip()
    return re.sub(r"\s+", " ", s).strip(" -_|/:")


def _merge_remix_labels(labels: list[str]) -> str | None:
    cleaned: list[str] = []
    for raw in labels:
        for part in re.split(r"\s*,\s*", str(raw or "")):
            c = _clean_remix_label(part)
            if c:
                cleaned.append(c)
    if not cleaned:
        return None

    deduped: list[str] = []
    for item in cleaned:
        item_norm = _normalize_match_text(item)
        if not item_norm:
            continue
        replaced = False
        skip = False
        for idx, existing in enumerate(deduped):
            ex_norm = _normalize_match_text(existing)
            if item_norm == ex_norm or item_norm in ex_norm:
                skip = True
                break
            if ex_norm in item_norm:
                deduped[idx] = item
                replaced = True
                break
        if not skip and not replaced:
            deduped.append(item)

    return ", ".join(deduped) if deduped else None


def extract_remix_from_title(
    title: str | None,
    existing_remix: str | None = None,
) -> tuple[str | None, str | None]:
    # Deterministically strips remix/version qualifiers from title and moves them into remix without duplication
    raw_title = str(title or "").strip()
    clean_existing = _clean_remix_label(existing_remix)
    if not raw_title:
        return None, (clean_existing or None)

    existing_parts = [
        _normalize_match_text(p)
        for p in re.split(r"\s*,\s*", clean_existing)
        if _normalize_match_text(p)
    ]

    found_remixes: list[str] = []

    def _strip_paren(match: re.Match[str]) -> str:
        inner = _clean_remix_label(match.group(1))
        if not inner:
            return " "
        inner_norm = _normalize_match_text(inner)
        matches_existing = any(
            inner_norm == ex or (len(ex) >= 3 and (ex in inner_norm or inner_norm in ex))
            for ex in existing_parts
        )
        if _REMIX_TAG_KEYWORDS_RE.search(inner) or matches_existing:
            found_remixes.append(inner)
            return " "
        return match.group(0)

    stripped_title = re.sub(
        r"[\(\[\{【「『]\s*([^\)\]\}】」』]+?)\s*[\)\]\}】」』]",
        _strip_paren,
        raw_title,
    )
    stripped_title = re.sub(r"\s+", " ", stripped_title).strip(" -_|/:")

    # Also catch trailing dash remix/version qualifiers (e.g. "Go Go Go Go! - Nightcore", "Song - Radio Edit")
    dash_match = re.match(r"^(?P<base>.+?)\s+[-–—]\s+(?P<tail>[^-–—]+)$", stripped_title)
    if dash_match:
        base_part = dash_match.group("base").strip()
        tail_part = _clean_remix_label(dash_match.group("tail"))
        tail_norm = _normalize_match_text(tail_part)
        tail_matches_existing = any(
            tail_norm == ex or (len(ex) >= 3 and (ex in tail_norm or tail_norm in ex))
            for ex in existing_parts
        )
        if base_part and tail_part and (_REMIX_TAG_KEYWORDS_RE.search(tail_part) or tail_matches_existing):
            found_remixes.append(tail_part)
            stripped_title = base_part

    final_title = stripped_title if stripped_title else raw_title
    merged_remix = _merge_remix_labels(found_remixes + ([clean_existing] if clean_existing else []))
    return final_title, merged_remix


def compute_text_similarity(expected: str | None, candidate: str | None, strip_feat: bool = False) -> float:
    # Computes a strict combined lexical + token-multiplicity similarity score in [0.0, 1.0]
    exp_raw = str(expected or "").strip()
    cand_raw = str(candidate or "").strip()
    if not exp_raw or not cand_raw:
        return 0.0

    if strip_feat:
        exp_raw = _FEAT_CLAUSE_RE.sub(" ", exp_raw)
        cand_raw = _FEAT_CLAUSE_RE.sub(" ", cand_raw)

    exp_norm = _normalize_match_text(exp_raw)
    cand_norm = _normalize_match_text(cand_raw)
    if not exp_norm or not cand_norm:
        return 0.0
    if exp_norm == cand_norm:
        return 1.0

    seq_ratio = difflib.SequenceMatcher(None, exp_norm, cand_norm).ratio()

    exp_words = _tokenize_match_words(exp_norm)
    cand_words = _tokenize_match_words(cand_norm)
    if not exp_words or not cand_words:
        return seq_ratio

    # Bag-of-words overlap preserving multiplicity (prevents "go" from matching "go go go go")
    remaining = list(cand_words)
    matched = 0
    for w in exp_words:
        if w in remaining:
            remaining.remove(w)
            matched += 1
    multiset_f1 = (2.0 * matched) / (len(exp_words) + len(cand_words))

    return round((seq_ratio * 0.5) + (multiset_f1 * 0.5), 4)


def detect_deterministic_drift(
    source_input: str,
    candidate_artists: list[str] | str | None,
    candidate_title: str | None,
    uploader: str = "",
) -> tuple[bool, str]:
    # Hard programmatic drift check catching artist replacement or severe title mutation (e.g. "89ers - Go Go Go Go!" -> "CORTIS - GO!")
    hints = parse_input_hints(source_input, uploader=uploader)
    hint_artist = hints["artist"]
    hint_title = hints["title"]

    if isinstance(candidate_artists, str):
        cand_artist_list = [a.strip() for a in re.split(r"\s*(?:,|&|/|;|\bfeat\.?\b|\bft\.?\b|\bx\b)\s*", candidate_artists, flags=re.IGNORECASE) if a.strip()]
    elif isinstance(candidate_artists, list):
        cand_artist_list = [str(a).strip() for a in candidate_artists if str(a).strip()]
    else:
        cand_artist_list = []

    cand_title = str(candidate_title or "").strip()
    reasons: list[str] = []

    # 1. Artist alignment check when input explicitly specifies an artist
    if hint_artist and cand_artist_list:
        hint_artist_ascii = _is_ascii_only(hint_artist)
        cand_joined = " ".join(cand_artist_list)
        cand_artist_ascii = _is_ascii_only(cand_joined)
        if hint_artist_ascii == cand_artist_ascii:
            hint_tokens = set(_tokenize_match_words(hint_artist))
            best_artist_sim = compute_text_similarity(hint_artist, cand_joined)
            matched_any = best_artist_sim >= 0.52

            if not matched_any:
                for ca in cand_artist_list:
                    ca_norm = _normalize_match_text(ca)
                    ha_norm = _normalize_match_text(hint_artist)
                    if ca_norm and ha_norm and (ca_norm in ha_norm or ha_norm in ca_norm):
                        matched_any = True
                        break
                    ca_tokens = set(_tokenize_match_words(ca))
                    if hint_tokens and ca_tokens and (hint_tokens & ca_tokens):
                        matched_any = True
                        break
                    if compute_text_similarity(hint_artist, ca) >= 0.52:
                        matched_any = True
                        break

            # Allow known stage-name refinement ONLY if candidate artist appears in source_input
            src_norm = _normalize_match_text(source_input)
            if not matched_any:
                for ca in cand_artist_list:
                    ca_norm = _normalize_match_text(ca)
                    if len(ca_norm) >= 2 and ca_norm in src_norm:
                        matched_any = True
                        break

            if not matched_any:
                reasons.append(
                    f"artist '{', '.join(cand_artist_list)}' does not match input artist '{hint_artist}'"
                )

    # 2. Title alignment check
    if hint_title and cand_title:
        hint_title_ascii = _is_ascii_only(hint_title)
        cand_title_ascii = _is_ascii_only(cand_title)
        if hint_title_ascii == cand_title_ascii:
            title_sim = compute_text_similarity(hint_title, cand_title, strip_feat=True)
            # Also compare after stripping non-remix parentheticals from candidate title if needed
            hint_no_paren = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]", " ", hint_title).strip()
            cand_no_paren = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]", " ", cand_title).strip()
            alt_sim = compute_text_similarity(hint_no_paren, cand_no_paren, strip_feat=True)
            best_title_sim = max(title_sim, alt_sim)

            if best_title_sim < 0.55:
                reasons.append(
                    f"title '{cand_title}' severely diverges from input title '{hint_title}' (sim={best_title_sim:.2f})"
                )

    if reasons:
        return True, "Deterministic drift guard: " + "; ".join(reasons)
    return False, ""


class SLM_work:
    SYSTEM_INSTRUCTION = (
        "You are a strict music metadata extractor. Output ONLY one valid JSON object and nothing else.\n"
        "Schema: "
        '{"artists": [str], "title": str, "album": str|null, "album_artist": str|null, '
        '"genre": str|null, "remix": str, "remixer": str|null, "year": int|null, "is_ambiguous": bool}.\n'
        "Rules:\n"
        "1. STAGE / GLAMOR NAME ONLY: Always use the artist's well-known stage/performing name (e.g. 'The Weeknd', 'Lady Gaga', 'Eminem', 'IU'), NEVER their legal/birth full name (e.g. NOT 'Abel Tesfaye', NOT 'Stefani Germanotta'). Split feat./ft./with/&/x/, into separate items. Never put the track title in artists.\n"
        "2. NATURAL CASING: Do NOT output ALL CAPS for artist or title unless the official stylization is genuinely all-caps (e.g. 'BTS', 'AC/DC', 'SZA'). Use proper Title Case or official capitalization.\n"
        "3. uploader vs artist vs remixer: YouTube uploaders are often reuploaders, lyric channels, Topic channels, or labels—ignore them unless they are the real artist. If they remixed the track, put the remix label/remixer in remix/remixer.\n"
        "4. STRICT NOISE REMOVAL: Strip M/V, MV, Official Video/Audio, Lyric Video, Lyrics, Visualizer, HD, 4K, 60fps, Explicit, Clean, Eng Sub, Full Ver., OST/Soundtrack wrappers, and outer brackets/quotes.\n"
        "5. REMIX / VERSION SEPARATION: Put ANY remix, remixer, speed/edit, or version label (e.g. 'Nightcore', 'Alan Walker Remix', 'Slowed + Reverb', 'Radio Edit', 'Sped Up', 'Acoustic') ONLY in 'remix' (no outer parentheses or release years; empty string if none). NEVER leave or duplicate remix/version tags inside 'title'.\n"
        "6. year: 4-digit release year integer or null (never resolutions, bitrates, or part numbers).\n"
        "7. ANTI-DRIFT GROUNDING: NEVER replace an explicitly named artist in the input (e.g. '89ers') with a different artist from search results (e.g. 'CORTIS'), and NEVER shorten/mutate the track title (e.g. 'Go Go Go Go!' -> 'GO!') to fit a more famous song. If SearXNG results describe a different song/artist, IGNORE those search results completely and extract strictly from the input. Never invent facts; use null if unknown."
    )

    def __init__(self, settings: dict = None) -> None:
        self.settings = settings if settings else get_settings()
        slm_cfg = self.settings.get("slm", {})

        self.base_url: str = str(slm_cfg.get("base_url", "http://127.0.0.1:11434")).rstrip("/")
        self.model_name: str = str(slm_cfg.get("model", "") or "").strip()
        self.keep_alive: str = str(slm_cfg.get("keep_alive", "5m"))
        self.timeout: int = int(slm_cfg.get("timeout", 60))

        self.is_ready: bool = False
        if not self.model_name:
            logger.info("Ollama SLM model is disabled in Ethorax settings.")
            return

        try:
            self.check_ollama()
            self.is_ready = True
        except Exception as e:
            logger.warning(f"Ollama is not ready. {e}")

    def check_ollama(self) -> bool:
        # Checks whether Ethorax Ollama server is reachable and has the configured SLM installed
        model_name = self.model_name
        if not model_name:
            raise Exception("No SLM model configured in Ethorax settings.")

        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=5)
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            raise Exception(f"Ollama server is not reachable at {self.base_url}: {e}")

        models = data.get("models", []) if isinstance(data, dict) else []
        installed_names = [
            str(m.get("model") or m.get("name") or "")
            for m in models
            if isinstance(m, dict)
        ]

        target_base = model_name[:-7] if model_name.endswith(":latest") else model_name
        for name in installed_names:
            installed_base = name.split(":")[0]
            if model_name == name or model_name == installed_base or target_base == name:
                logger.info(f"Model {model_name} is ready at {self.base_url}.")
                return True

        model_list_str = ", ".join(installed_names) if installed_names else "none"
        raise Exception(f"Model {model_name} is not installed. Installed models: {model_list_str}.")

    def _calculate_confidence(self, json_output: dict) -> float:
        if json_output.get("is_ambiguous") is True:
            return 0.2

        score = 1.0
        artists = json_output.get("artists") or json_output.get("artist") or []
        title = json_output.get("title") or json_output.get("song_name") or ""

        if not artists:
            score -= 0.35
        if not title:
            score -= 0.35

        return round(max(score, 0.0), 2)

    @staticmethod
    def _extract_json_dict(raw_content: str) -> dict:
        cleaned = raw_content.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s*```$", "", cleaned)
            cleaned = cleaned.strip()

        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if match:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, dict):
                return parsed

        raise ValueError("Model output did not contain a valid JSON object.")

    _NOISE_CORE_PATTERN = (
        r"(?:"
        r"official\s+(?:music\s+)?(?:video|audio|lyric(?:s)?\s+video|visualizer|mv|m/v|hd\s+video)"
        r"|music\s+video"
        r"|lyric(?:s)?\s+video"
        r"|color\s+coded(?:\s+lyrics)?"
        r"|han\s*/\s*rom\s*/\s*eng"
        r"|eng(?:lish)?\s+sub(?:s|titles)?"
        r"|performance\s+video"
        r"|dance\s+practice(?:\s+video)?"
        r"|special\s+clip"
        r"|m\s*/\s*v"
        r"|m\.v\.?"
        r"|mv"
        r"|visualizer"
        r"|lyrics?"
        r"|audio(?:\s+only)?"
        r"|explicit"
        r"|clean\s+version"
        r"|full\s+ver(?:sion)?\.?"
        r"|hq|hd|uhd|4k|8k|1080p|720p|60fps|320kbps"
        r")"
    )

    _BRACKETED_NOISE_RE = re.compile(
        r"[\(\[\{【「『]\s*" + _NOISE_CORE_PATTERN + r"(?:\s*[\|/\-•]\s*" + _NOISE_CORE_PATTERN + r")*\s*[\)\]\}】」』]",
        flags=re.IGNORECASE,
    )
    _TRAILING_NOISE_RE = re.compile(
        r"(?:\s*[\|\-–—/:]\s*|\s+)" + _NOISE_CORE_PATTERN + r"\s*$",
        flags=re.IGNORECASE,
    )
    _LEADING_NOISE_RE = re.compile(
        r"^\s*" + _NOISE_CORE_PATTERN + r"(?:\s*[\|\-–—/:]\s*|\s+)",
        flags=re.IGNORECASE,
    )
    _EXACT_NOISE_RE = re.compile(
        r"^\s*" + _NOISE_CORE_PATTERN + r"\s*$",
        flags=re.IGNORECASE,
    )

    @classmethod
    def _strip_video_noise(cls, text: str | None) -> str:
        if not text:
            return ""
        cleaned = str(text)
        prev = None
        while cleaned != prev:
            prev = cleaned
            cleaned = cls._BRACKETED_NOISE_RE.sub(" ", cleaned)
            cleaned = cls._TRAILING_NOISE_RE.sub("", cleaned)
            cleaned = cls._LEADING_NOISE_RE.sub("", cleaned)
            cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" \t\r\n-|/:")
        if cls._EXACT_NOISE_RE.match(cleaned):
            return ""
        return cleaned

    @staticmethod
    def _clean_str(value) -> str | None:
        if value is None:
            return None
        s = str(value).strip()
        if not s or s.lower() in ("null", "none", "unknown", "n/a"):
            return None
        return s

    @staticmethod
    def _clean_artists(value) -> list[str]:
        if not value:
            return []
        if isinstance(value, str):
            val = value.strip()
            return [val] if val else []
        if isinstance(value, list):
            result = []
            for item in value:
                s = str(item).strip()
                if s and s.lower() not in ("null", "none", "unknown", "n/a"):
                    result.append(s)
            return result
        return []

    @staticmethod
    def _clean_year(value) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        match = re.search(r"\b(19\d{2}|20\d{2})\b", str(value))
        if match:
            return int(match.group(1))
        return None

    def get_clean_metadata(
        self,
        dirty_title: str,
        search_context: str = "",
        missing_fields: list[str] = None,
        uploader: str = "",
    ) -> Metadata_SLM:
        PIPELINE = f"{self.__class__.__name__}.{inspect.currentframe().f_code.co_name}"

        if not self.is_ready:
            try:
                self.check_ollama()
                self.is_ready = True
            except Exception as e:
                raise Exception(f"Ollama is not ready. {e}")

        sanitized_title = self._strip_video_noise(dirty_title) or dirty_title
        prompt_parts = [f"Video Title: {sanitized_title}"]
        if uploader:
            prompt_parts.append(f"YouTube Uploader: {uploader}")
        if missing_fields:
            prompt_parts.append(f"Missing fields to fill: {', '.join(missing_fields)}")
        if search_context:
            prompt_parts.append(f"SearXNG Context:\n{search_context}")
        prompt_parts.append("Extract clean music metadata JSON now.")
        full_prompt = "\n\n".join(prompt_parts)

        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": self.SYSTEM_INSTRUCTION},
                {"role": "user", "content": full_prompt},
            ],
            "stream": False,
            "keep_alive": self.keep_alive,
            "format": "json",
            "options": {
                "temperature": 0.0,
                "num_predict": 320,
            },
        }

        raw_content = ""
        try:
            response = requests.post(
                f"{self.base_url}/api/chat",
                json=payload,
                timeout=self.timeout,
            )
            response.raise_for_status()
            data = response.json()
            raw_content = str(data.get("message", {}).get("content", ""))

            parsed = self._extract_json_dict(raw_content)
            output = Metadata_SLM()
            raw_title = self._clean_str(parsed.get("title") or parsed.get("song_name"))
            output.song_name = self._clean_str(self._strip_video_noise(raw_title)) if raw_title else None

            raw_artists = self._clean_artists(parsed.get("artists") or parsed.get("artist"))
            output.artist = [
                cleaned_a
                for a in raw_artists
                if (cleaned_a := self._clean_str(self._strip_video_noise(a)))
            ]

            output.album = self._clean_str(parsed.get("album"))
            output.album_artist = self._clean_str(parsed.get("album_artist"))
            output.genre = self._clean_str(parsed.get("genre"))

            remix_val = self._clean_str(parsed.get("remix"))
            remixer_val = self._clean_str(parsed.get("remixer"))
            raw_remix = remix_val or remixer_val
            output.remix = self._clean_str(self._strip_video_noise(raw_remix)) if raw_remix else None
            if not output.remix:
                input_hints = parse_input_hints(dirty_title, uploader=uploader)
                if input_hints["remix"]:
                    output.remix = input_hints["remix"]

            output.song_name, output.remix = extract_remix_from_title(output.song_name, output.remix)
            output.year = self._clean_year(parsed.get("year"))
            output.confidence = self._calculate_confidence(parsed)
            return output
        except Exception as e:
            logger.error(f"Failed to parse text from Ollama: {e}")
            logger.error(f"    Input: {dirty_title}")
            logger.error(f"    Output: {raw_content}")
            raise

    REVALIDATION_INSTRUCTION = (
        "You are a strict music metadata ReAct auditor and drift detector. Output ONLY one valid JSON object and nothing else.\n"
        "Schema: "
        '{"is_satisfied": bool, "has_music_drift": bool, "drift_reason": str, '
        '"artists": [str]|null, "title": str|null, "album": str|null, "album_artist": str|null, '
        '"genre": str|null, "remix": str|null, "year": int|null, "followup_query": str|null}.\n'
        "Audit Rules:\n"
        "1. INPUT-TO-OUTPUT ALIGNMENT (DRIFT CHECK): Compare INPUT (source title/filename/uploader/existing tags) against CANDIDATE OUTPUT.\n"
        "   - Set has_music_drift=true if the candidate artist/title/album/year clearly belongs to a DIFFERENT song/artist than the input without evidence in input or search context, or if video/channel noise leaked into fields.\n"
        "   - Never invent facts. If a field cannot be verified from input or search context, set it to null rather than guessing.\n"
        "2. STAGE / GLAMOR NAME, NATURAL CASING & REMIX SEPARATION: Artists must use canonical stage/performing names with natural casing (not ALL CAPS unless official like BTS/AC/DC/SZA). Keep 'title' strictly clean: move ANY remix/version tag like '(Nightcore)', '(Remix)', '(Slowed + Reverb)', or '(Radio Edit)' out of 'title' and into 'remix' only.\n"
        "3. SATISFACTION & FOLLOW-UP: Set is_satisfied=true ONLY when there is no music drift, core available fields are clean/accurate, and no better search query is needed. If evidence is thin or ambiguous, provide a concise 'followup_query' (artist + track + album/year/musicbrainz/genius) and set is_satisfied=false."
    )

    def revalidate_metadata(
        self,
        source_input: str,
        candidate: Metadata_SLM,
        search_context: str = "",
        uploader: str = "",
        existing_tags: str = "",
        critique_notes: str = "",
    ) -> dict:
        # Post-extraction ReAct critic that checks input-to-output satisfaction and detects music drift
        if not self.is_ready:
            try:
                self.check_ollama()
                self.is_ready = True
            except Exception as e:
                raise Exception(f"Ollama is not ready. {e}")

        cand_summary = {
            "artists": candidate.artist or [],
            "title": candidate.song_name,
            "album": candidate.album,
            "album_artist": candidate.album_artist,
            "genre": candidate.genre,
            "remix": candidate.remix,
            "year": candidate.year,
            "confidence": candidate.confidence,
        }
        prompt_parts = [
            f"Original Input: {source_input}",
        ]
        if uploader:
            prompt_parts.append(f"Uploader / Channel: {uploader}")
        if existing_tags:
            prompt_parts.append(f"Preserved Existing Tags: {existing_tags}")
        prompt_parts.append(f"Candidate Extracted Metadata: {json.dumps(cand_summary, ensure_ascii=False)}")
        if search_context:
            prompt_parts.append(f"Evidence Context:\n{search_context[:1800]}")
        if critique_notes:
            prompt_parts.append(f"Prior Audit Notes: {critique_notes}")
        prompt_parts.append("Audit input-to-output satisfaction and drift now.")

        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": self.REVALIDATION_INSTRUCTION},
                {"role": "user", "content": "\n\n".join(prompt_parts)},
            ],
            "stream": False,
            "keep_alive": self.keep_alive,
            "format": "json",
            "options": {
                "temperature": 0.0,
                "num_predict": 320,
            },
        }

        resp = requests.post(f"{self.base_url}/api/chat", json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        raw_content = str(data.get("message", {}).get("content", ""))
        parsed = self._extract_json_dict(raw_content)

        repaired = Metadata_SLM()
        raw_title = self._clean_str(parsed.get("title") if "title" in parsed else candidate.song_name)
        repaired.song_name = self._clean_str(self._strip_video_noise(raw_title)) if raw_title else None

        if "artists" in parsed and parsed.get("artists") is not None:
            raw_artists = self._clean_artists(parsed.get("artists"))
            repaired.artist = [
                cleaned_a
                for a in raw_artists
                if (cleaned_a := self._clean_str(self._strip_video_noise(a)))
            ]
        else:
            repaired.artist = list(candidate.artist) if candidate.artist else []

        repaired.album = self._clean_str(parsed.get("album") if "album" in parsed else candidate.album)
        repaired.album_artist = self._clean_str(
            parsed.get("album_artist") if "album_artist" in parsed else candidate.album_artist
        )
        repaired.genre = self._clean_str(parsed.get("genre") if "genre" in parsed else candidate.genre)

        raw_remix = parsed.get("remix") if "remix" in parsed else candidate.remix
        clean_remix = self._clean_str(raw_remix)
        repaired.remix = self._clean_str(self._strip_video_noise(clean_remix)) if clean_remix else None
        if not repaired.remix:
            reval_hints = parse_input_hints(source_input, uploader=uploader)
            if reval_hints["remix"]:
                repaired.remix = reval_hints["remix"]
        repaired.song_name, repaired.remix = extract_remix_from_title(repaired.song_name, repaired.remix)

        raw_year = parsed.get("year") if "year" in parsed else candidate.year
        repaired.year = self._clean_year(raw_year)

        has_drift = bool(parsed.get("has_music_drift", False))
        drift_reason = str(parsed.get("drift_reason") or "").strip()
        followup_query = self._clean_str(parsed.get("followup_query")) or ""

        # Hard programmatic drift check overrides overly lenient small-model self-audits
        det_drift, det_reason = detect_deterministic_drift(
            source_input=source_input,
            candidate_artists=repaired.artist,
            candidate_title=repaired.song_name,
            uploader=uploader,
        )
        if det_drift:
            has_drift = True
            drift_reason = f"{det_reason} | {drift_reason}".strip(" |")

        is_satisfied = bool(parsed.get("is_satisfied", not has_drift)) and not has_drift

        if has_drift:
            repaired.confidence = 0.10
        elif is_satisfied:
            repaired.confidence = max(float(candidate.confidence or 0.0), 0.85)
        else:
            repaired.confidence = min(float(candidate.confidence or 0.6), 0.65)

        return {
            "is_satisfied": is_satisfied,
            "has_music_drift": has_drift,
            "drift_reason": drift_reason,
            "followup_query": followup_query,
            "metadata": repaired,
        }
