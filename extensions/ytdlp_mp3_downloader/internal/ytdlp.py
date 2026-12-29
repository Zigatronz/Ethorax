from __future__ import annotations
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional
import browser_cookie3
import yt_dlp

from .logger import get_logger
from .metadata_struct import Metadata_YouTube
from .settings import get_settings

logger = get_logger(__name__)


def scrape_youtube_cookies(settings: Optional[Dict[str, Any]] = None) -> bool:
    # Extracts browser session cookies and writes them into Netscape text format inside extension userdata
    setting = settings if settings else get_settings()
    cookie_file = Path(setting["yt_downloader"]["cookie_file"]).resolve()
    cookie_file.parent.mkdir(parents=True, exist_ok=True)

    browser_functions = [
        ('Firefox', browser_cookie3.firefox),
        ('Edge', browser_cookie3.edge),
        ('Brave', browser_cookie3.brave),
        ('Opera', browser_cookie3.opera),
        ('Chrome', browser_cookie3.chrome),
    ]

    combined_jar = None
    got_cookies = False
    for name, fetch_function in browser_functions:
        try:
            cookies = fetch_function(domain_name='.youtube.com')
            if cookies is None:
                continue

            if combined_jar is None:
                combined_jar = cookies
            else:
                for cookie in cookies:
                    combined_jar.set_cookie(cookie)
            got_cookies = True
            logger.info(f"Scraped active session tokens from: {name}")
        except Exception:
            logger.log(logging.INFO if ("INF" if got_cookies else "WRN") == 'INF' else (logging.WARNING if ("INF" if got_cookies else "WRN") == 'WRN' else logging.ERROR), f"Failed to scrape active session tokens from: {name}")
            continue

    if combined_jar is None:
        logger.error("Failed to scrape active session tokens from any browser.")
        raise Exception("Failed to scrape active session tokens from any browser.")

    # Compile memory blocks into Netscape text file layout
    cookie_file_content = (
        "# Netscape HTTP Cookie File\n"
        "# http://curl.haxx.se/rfc/cookie_spec.html\n"
        "# This is a generated file! Do not edit.\n\n"
    )
    
    for cookie in combined_jar:
        domain = str(cookie.domain)
        include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        path = str(cookie.path)
        secure = "TRUE" if cookie.secure else "FALSE"
        expires = str(cookie.expires) if cookie.expires is not None else str(int(time.time()) + 31536000)
        name = str(cookie.name)
        value = str(cookie.value)
        
        cookie_file_content += f"{domain}\t{include_subdomains}\t{path}\t{secure}\t{expires}\t{name}\t{value}\n"

    with open(cookie_file, "w", encoding="utf-8") as f:
        f.write(cookie_file_content)

    return True


def make_hook(progress_callback : callable):
    """
    Creates a custom yt-dlp hook that forwards data to Flet.
    """
    def custom_hook(d):
        if d['status'] == 'downloading':
            percent_str = d.get('_percent_str', '0%').replace('%', '').strip()
            try:
                percent = float(percent_str)
                progress_callback(f"Downloading {percent:.0f}%")
            except ValueError:
                pass
        elif d['status'] == 'finished':
            progress_callback("Converting...")
    return custom_hook

def get_video_id(url):
    ydl_opts = {
        'skip_download': True,
        'quiet': True,
        'no_warnings': True
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)
        return info.get('id')

def ytdlp(
    url: str,
    progress_callback: Optional[Callable[[str], None]] = None,
    settings: Optional[Dict[str, Any]] = None,
) -> Metadata_YouTube:
    setting = settings if settings else get_settings()
    cookie_file = Path(setting["yt_downloader"]["cookie_file"]).resolve()
    output_folder = Path(setting["app"]["download_folder"]).resolve()
    output_folder.mkdir(parents=True, exist_ok=True)
    metadata = Metadata_YouTube()

    if cookie_file.is_file():
        logger.info("Existing cookie file found. Using it for authentication.")
        has_cookies = True
    else:
        try:
            has_cookies = bool(scrape_youtube_cookies(settings=setting))
        except Exception:
            has_cookies = False

    ydl_params = {
        'format': 'bestaudio/best',
        'outtmpl': str(output_folder / '%(uploader)s - %(title)s.%(ext)s'),
        'writethumbnail': True,
        'allowed_extractors': ['default'],
        'postprocessors': [
            {
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'mp3',
                'preferredquality': '192',
            },
            {
                'key': 'FFmpegMetadata',
                'add_metadata': True,   # Automatically injects Title, Artist, etc., into MP3 tags
            },
            {
                'key': 'EmbedThumbnail',
                'already_have_thumbnail': True,
            }
        ],
        'extract_flat': False,
        'noplaylist': True,
        'quiet': False,
    }

    if progress_callback:
        ydl_params['quiet'] = True
        ydl_params['progress_hooks'] = [make_hook(progress_callback)]
    
    if has_cookies and cookie_file.is_file():
        ydl_params['cookiefile'] = str(cookie_file)

        # Avoid forcing player_js_variant='web', which triggers yt-dlp's
        # 'new_player_ytcfg' UnboundLocalError on YouTube extractor paths.
        ydl_params['extractor_args'] = {
            'youtube': {
                'player_client': ['web', 'android'],
            }
        }

        # Mimic a standard Windows Firefox browser to align perfectly with cookies
        ydl_params['http_headers'] = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.5',
        }
    else:
        logger.warning("No browser tokens generated. Defaulting to standard stream request.")

    try:
        if progress_callback:
            progress_callback("Downloading...")
        logger.info(f"Starting download for URL: {url}")
        start_time = time.time()
        try:
            with yt_dlp.YoutubeDL(ydl_params) as ydl:
                info_dict = ydl.extract_info(url, download=True)
        except Exception as extract_exc:
            err_text = str(extract_exc)
            should_retry = (
                "new_player_ytcfg" in err_text
                or "player_js_variant" in err_text
                or "cookiefile" in ydl_params
            )
            if not should_retry:
                raise
            logger.warning(
                f"yt-dlp extraction failed ({extract_exc}); retrying with default extractor args."
            )
            fallback_params = dict(ydl_params)
            fallback_params.pop("cookiefile", None)
            fallback_params.pop("extractor_args", None)
            fallback_params.pop("http_headers", None)
            with yt_dlp.YoutubeDL(fallback_params) as ydl:
                info_dict = ydl.extract_info(url, download=True)
            if isinstance(info_dict, dict) and info_dict.get('entries'):
                info_dict = next((entry for entry in info_dict['entries'] if entry), info_dict)
            requested_downloads = info_dict.get('requested_downloads', [])
            
            if requested_downloads:
                final_path = requested_downloads[-1].get('filepath')
            else:
                final_path = info_dict.get('_filename')

            metadata.file_path = final_path
            metadata.id = info_dict.get('id')
            metadata.title = info_dict.get('title')
            metadata.track = info_dict.get('track')
            metadata.uploader = info_dict.get('uploader')
            metadata.artist = info_dict.get('artist')
            metadata.album = info_dict.get('album')
            metadata.album_artist = info_dict.get('album_artist')
            metadata.genre = info_dict.get('genre')
            metadata.release_year = info_dict.get('release_year')
            metadata.creators = info_dict.get('creators')
            metadata.duration = info_dict.get('duration')
            metadata.view_count = info_dict.get('view_count')
            metadata.description = info_dict.get('description')
            upload_date_str = info_dict.get('upload_date')
            if upload_date_str:
                try:
                    metadata.upload_date = datetime.strptime(upload_date_str, '%Y%m%d')
                except ValueError:
                    metadata.upload_date = None
            metadata.url = info_dict.get('webpage_url')
            metadata.artwork_url = info_dict.get('thumbnail')

            # get local thumbnail instead if exists
            thumb_exts = [
                '.png',
                '.jpg',
                '.jpeg',
                '.webp',
            ]
            base_path = Path(metadata.file_path).resolve()
            for ext in thumb_exts:
                thumb_path = base_path.with_suffix(ext)
                if thumb_path.is_file():
                    metadata.artwork_url = str(thumb_path)
                    break

            end_time = time.time()
            logger.info(f"Download completed in {end_time - start_time:.2f} seconds.")

            if progress_callback:
                progress_callback("Downloaded")
            return metadata
    except Exception as e:
        logger.error(f"An error occurred while downloading: {e}")
        if progress_callback:
            progress_callback("Failed")
        raise
