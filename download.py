from __future__ import annotations

import os
from typing import Optional, List

import requests
from yt_dlp import YoutubeDL

AUDIO_EXTS = {"mp3", "m4a", "wav", "flac", "ogg", "opus", "aac"}


def _is_direct_audio(url: str) -> bool:
    lower = url.lower()
    return any(lower.endswith(f".{ext}") for ext in AUDIO_EXTS)


def _download_direct(url: str, output_dir: str) -> Optional[str]:
    os.makedirs(output_dir, exist_ok=True)
    name = url.rstrip("/").split("/")[-1]
    dest = os.path.join(output_dir, name)
    try:
        with requests.get(url, stream=True, timeout=30) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
        return dest
    except Exception:
        return None


def _ydlp_first_url(query: str, default_search: str, extractor_args: Optional[dict] = None) -> Optional[str]:
    ydl_opts = {
        "quiet": True,
        "skip_download": True,
        "extract_flat": True,
        "noplaylist": True,
        "default_search": default_search,
    }
    if extractor_args:
        ydl_opts["extractor_args"] = extractor_args
    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"{default_search}1:{query}", download=False)
            entries = (info or {}).get("entries") or []
            if not entries:
                return None
            entry = entries[0] or {}
            url = entry.get("url") or entry.get("webpage_url")
            if not url:
                return None
            if default_search.startswith("yt") and not str(url).startswith("http"):
                return f"https://www.youtube.com/watch?v={url}"
            return url
    except Exception:
        return None


def _internet_archive_first_url(query: str) -> Optional[str]:
    params = {
        "q": f"({query}) AND mediatype:(audio)",
        "fl[]": ["identifier", "title"],
        "rows": "1",
        "output": "json",
    }
    try:
        resp = requests.get("https://archive.org/advancedsearch.php", params=params, timeout=10)
        if not resp.ok:
            return None
        data = resp.json()
        docs = (data.get("response") or {}).get("docs", []) or []
        if not docs:
            return None
        identifier = docs[0].get("identifier")
        if not identifier:
            return None
        return f"https://archive.org/details/{identifier}"
    except Exception:
        return None


def _chatgpt_first_url(query: str) -> Optional[str]:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return None
    try:
        from openai import OpenAI  # type: ignore
    except Exception:
        return None

    client = OpenAI()
    system_prompt = (
        "Suggest a single direct, publicly accessible URL to listen to the requested song. "
        "Prefer official sources or free/public archives. Return only raw JSON: {\"url\": \"...\"}."
    )
    user_prompt = f"Find one playable link for: '{query}'."
    try:
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.2,
        )
        content = (resp.choices[0].message.content or "").strip()
        # Minimal parse
        import json as _json

        data = _json.loads(content)
        url = data.get("url")
        if isinstance(url, str) and url.startswith("http"):
            return url
    except Exception:
        return None
    return None


def resolve_query_to_url(query: str) -> Optional[str]:
    """
    Resolve a text query to a playable URL by trying multiple sources in order:
    1) SoundCloud search, 2) YouTube search, 3) Internet Archive, 4) ChatGPT suggestion.
    Returns a full URL or None if nothing found.
    """
    if not query or query.startswith("http"):
        return query

    # 1) SoundCloud
    sc = _ydlp_first_url(query, default_search="scsearch")
    if sc:
        return sc

    # 2) YouTube (android client)
    yt = _ydlp_first_url(query, default_search="ytsearch", extractor_args={"youtube": {"player_client": ["android"]}})
    if yt:
        return yt

    # 3) Internet Archive
    ia = _internet_archive_first_url(query)
    if ia:
        return ia

    # 4) ChatGPT suggestion
    cg = _chatgpt_first_url(query)
    if cg:
        return cg

    return None


def download_audio(video_url: str, output_dir: str, audio_format: str = "mp3", retries: int = 2) -> Optional[str]:
    os.makedirs(output_dir, exist_ok=True)
    if _is_direct_audio(video_url):
        return _download_direct(video_url, output_dir)

    audio_format = (audio_format or "mp3").lower()
    preferred_codec = "mp3" if audio_format == "mp3" else "m4a"
    format_selector = (
        "bestaudio[ext=m4a]/bestaudio/best" if preferred_codec == "m4a" else "bestaudio/best"
    )
    outtmpl = os.path.join(output_dir, "%(title)s.%(ext)s")
    ydl_opts = {
        "format": format_selector,
        "outtmpl": outtmpl,
        "noplaylist": True,
        "quiet": True,
        "retries": max(0, retries),
        "overwrites": False,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": preferred_codec,
                "preferredquality": "0",
            }
        ],
        "extractor_args": {"youtube": {"player_client": ["android"]}},
        "concurrent_fragment_downloads": 1,
    }
    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(video_url, download=True)
            title = info.get("title") or "audio"
            final_path = os.path.join(output_dir, f"{title}.{preferred_codec}")
            return final_path if os.path.exists(final_path) else None
    except Exception:
        return None
