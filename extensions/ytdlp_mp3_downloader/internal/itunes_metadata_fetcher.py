from __future__ import annotations
import requests
from datetime import datetime
from .metadata_struct import Metadata_ITunes
from .logger import get_logger

logger = get_logger(__name__)
import inspect

def itunes_metadata_fetcher(
    song_title: str,
    expected_artist: str | None = None,
    expected_title: str | None = None,
) -> Metadata_ITunes:
    """
    Fetches metadata from the iTunes Search API and strictly verifies candidate artist/title
    similarity across top results to prevent unrelated trending tracks from causing drift.
    """
    import re
    from .slm_work import compute_text_similarity, parse_input_hints

    hints = parse_input_hints(song_title)
    exp_artist = (expected_artist or hints["artist"] or "").strip()
    exp_title = (expected_title or hints["title"] or "").strip()
    search_term = f"{exp_artist} {exp_title}".strip() if (exp_artist and exp_title) else (hints["clean_query"] or str(song_title).strip())

    url = "https://itunes.apple.com/search"
    parameters = {
        "term": search_term,
        "media": "music",
        "limit": 10,
    }

    try:
        response = requests.get(url, params=parameters, timeout=10)
        response.raise_for_status()
        data = response.json()

        if not isinstance(data, dict):
            raise ValueError("Unexpected response format: expected a dictionary.")

        results = data.get("results") or []
        if not results:
            raise ValueError("No matching track found.", search_term)

        best_track: dict | None = None
        best_score: float = -1.0

        for track in results:
            if not isinstance(track, dict):
                continue
            cand_title = str(track.get("trackName") or "").strip()
            cand_artist = str(track.get("artistName") or "").strip()
            if not cand_title or not cand_artist:
                continue

            cand_title_base = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]", " ", cand_title).strip()
            title_sim = max(
                compute_text_similarity(exp_title or search_term, cand_title, strip_feat=True),
                compute_text_similarity(exp_title or search_term, cand_title_base, strip_feat=True),
            )

            if exp_artist:
                artist_sim = compute_text_similarity(exp_artist, cand_artist, strip_feat=True)
                if artist_sim < 0.58 or title_sim < 0.58:
                    continue
                score = (artist_sim * 0.5) + (title_sim * 0.5)
            else:
                combo_sim = compute_text_similarity(search_term, f"{cand_artist} {cand_title}", strip_feat=True)
                if max(title_sim, combo_sim) < 0.65:
                    continue
                score = max(title_sim, combo_sim)

            if score > best_score:
                best_score = score
                best_track = track

        if best_track is None:
            logger.info(
                f"iTunes results rejected by anti-drift verifier for query='{search_term}' "
                f"(expected_artist='{exp_artist}', expected_title='{exp_title}')."
            )
            raise ValueError("No verified matching track found on iTunes.", search_term)

        metadata = Metadata_ITunes()
        metadata.trackName = best_track.get("trackName")
        metadata.artistName = best_track.get("artistName")
        metadata.collectionName = best_track.get("collectionName")
        release_date_raw = best_track.get("releaseDate")
        if release_date_raw:
            metadata.releaseDate = datetime.fromisoformat(release_date_raw.replace("Z", "+00:00"))
        metadata.primaryGenreName = best_track.get("primaryGenreName")
        artwork_url = best_track.get("artworkUrl100")
        if artwork_url:
            metadata.artworkUrl100 = artwork_url.replace("100x100bb", "600x600bb")

        logger.info(
            f"iTunes verified match (score={best_score:.2f}): '{metadata.artistName} - {metadata.trackName}' "
            f"for query='{search_term}'"
        )
        return metadata

    except Exception as e:
        logger.debug(f"iTunes lookup skipped/unmatched for '{search_term}': {e}")
        raise
