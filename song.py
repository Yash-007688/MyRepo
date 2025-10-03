from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
from dataclasses import dataclass
from typing import Iterable, List, Optional, Protocol

import requests
from rich.console import Console
from rich.table import Table
from yt_dlp import YoutubeDL


# ---------- Data structures ----------

@dataclass
class SearchResult:
    title: str
    url: str
    source: str
    channel: str | None = None
    duration: int | None = None


class Provider(Protocol):
    name: str

    def search(self, query: str, max_results: int = 8) -> List[SearchResult]:
        ...


# ---------- Providers ----------

class YouTubeProvider:
    name = "youtube"

    def search(self, query: str, max_results: int = 8) -> List[SearchResult]:
        ydl_opts = {
            "quiet": True,
            "skip_download": True,
            "extract_flat": True,
            "noplaylist": True,
            "default_search": "ytsearch",
            "extractor_args": {"youtube": {"player_client": ["android"]}},
        }
        results: List[SearchResult] = []
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch{max_results}:{query}", download=False)
            if info and "entries" in info:
                for entry in info["entries"] or []:
                    if not entry:
                        continue
                    title = entry.get("title") or ""
                    url = entry.get("url") or entry.get("webpage_url")
                    channel = entry.get("uploader") or entry.get("channel") or ""
                    duration = entry.get("duration")
                    full_url = (
                        f"https://www.youtube.com/watch?v={url}" if url and not str(url).startswith("http") else url
                    )
                    if not full_url:
                        continue
                    results.append(
                        SearchResult(
                            title=title,
                            url=full_url,
                            source=self.name,
                            channel=channel or None,
                            duration=duration,
                        )
                    )
        return results


class SoundCloudProvider:
    name = "soundcloud"

    def search(self, query: str, max_results: int = 8) -> List[SearchResult]:
        ydl_opts = {
            "quiet": True,
            "skip_download": True,
            "extract_flat": True,
            "noplaylist": True,
            "default_search": "scsearch",
        }
        results: List[SearchResult] = []
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"scsearch{max_results}:{query}", download=False)
            if info and "entries" in info:
                for entry in info["entries"] or []:
                    if not entry:
                        continue
                    title = entry.get("title") or ""
                    url = entry.get("url") or entry.get("webpage_url")
                    channel = entry.get("uploader") or entry.get("channel") or ""
                    duration = entry.get("duration")
                    if not url:
                        continue
                    results.append(
                        SearchResult(
                            title=title,
                            url=url,
                            source=self.name,
                            channel=channel or None,
                            duration=duration,
                        )
                    )
        return results


class InternetArchiveProvider:
    name = "internet_archive"

    def search(self, query: str, max_results: int = 8) -> List[SearchResult]:
        params = {
            "q": f"({query}) AND mediatype:(audio)",
            "fl[]": ["identifier", "title"],
            "rows": str(max_results),
            "output": "json",
        }
        resp = requests.get("https://archive.org/advancedsearch.php", params=params, timeout=10)
        results: List[SearchResult] = []
        if resp.ok:
            data = resp.json()
            for doc in (data.get("response") or {}).get("docs", []) or []:
                identifier = doc.get("identifier")
                title = doc.get("title") or identifier or ""
                if not identifier:
                    continue
                item_url = f"https://archive.org/details/{identifier}"
                results.append(SearchResult(title=title, url=item_url, source=self.name))
        return results


_URL_RE = re.compile(r"https?://[^\s\]\)\"]+", re.IGNORECASE)


class ChatGPTProvider:
    name = "chatgpt"

    def search(self, query: str, max_results: int = 8) -> List[SearchResult]:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            return []
        try:
            from openai import OpenAI  # type: ignore
        except Exception:
            return []

        client = OpenAI()
        system_prompt = (
            "You are a helpful assistant that suggests direct, publicly accessible URLs to listen to a specific song. "
            "Prefer official sources or free/public archives. If multiple candidates exist, return a concise list. "
            "Return strict JSON with a 'results' array of objects: {title, url, source, channel?, duration?}."
        )
        user_prompt = (
            f"Find playable links for this song query: '{query}'. Return no more than {max_results} high-quality options."
        )
        try:
            resp = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.2,
            )
            content = resp.choices[0].message.content or ""
        except Exception:
            return []

        items: List[SearchResult] = []
        try:
            data = json.loads(content)
            for r in (data.get("results") or [])[:max_results]:
                url = r.get("url")
                title = r.get("title") or query
                source = r.get("source") or "chatgpt"
                channel = r.get("channel")
                duration = r.get("duration")
                if not url:
                    continue
                items.append(SearchResult(title=title, url=url, source=source, channel=channel, duration=duration))
        except Exception:
            urls = _URL_RE.findall(content)
            for url in urls[:max_results]:
                items.append(SearchResult(title=query, url=url, source=self.name))
        return items


# ---------- Aggregator ----------

def aggregate_search(query: str, providers: Iterable[Provider], max_results: int = 8) -> List[SearchResult]:
    aggregated: List[SearchResult] = []
    for provider in providers:
        try:
            aggregated.extend(provider.search(query, max_results=max_results))
        except Exception:
            continue
    seen = set()
    unique: List[SearchResult] = []
    for r in aggregated:
        if r.url in seen:
            continue
        seen.add(r.url)
        unique.append(r)
    return unique


# ---------- Downloader ----------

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


# ---------- CLI ----------

console = Console()


def _print_results(results: List[SearchResult]) -> None:
    table = Table(show_header=True, header_style="bold magenta")
    table.add_column("#", justify="right", width=3)
    table.add_column("Title", overflow="fold")
    table.add_column("Source", width=14)
    table.add_column("Channel", overflow="fold")
    table.add_column("Duration (s)", justify="right")
    for idx, r in enumerate(results, start=1):
        table.add_row(str(idx), r.title, r.source, r.channel or "", str(r.duration or ""))
    console.print(table)


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Search and download a song from multiple sources")
    parser.add_argument("query", help="Search query, e.g., 'artist - song title'")
    parser.add_argument("--out", required=True, help="Output directory to save the audio file")
    parser.add_argument("--format", choices=["mp3", "m4a"], default="mp3", help="Audio format")
    parser.add_argument("--max-results", type=int, default=8, help="Per-provider results to consider")
    parser.add_argument(
        "--providers",
        default="youtube,soundcloud,internet_archive,chatgpt",
        help="Comma-separated providers: youtube,soundcloud,internet_archive,chatgpt",
    )
    parser.add_argument("--interactive", action="store_true", help="Pick from a list of results")
    parser.add_argument("--pick-index", type=int, default=0, help="Zero-based index to pick when not interactive")
    parser.add_argument("--try-all", action="store_true", help="Try results sequentially until one downloads")
    return parser.parse_args(argv)


def _load_providers(names_csv: str) -> List[Provider]:
    mapping: dict[str, Provider] = {
        "youtube": YouTubeProvider(),
        "soundcloud": SoundCloudProvider(),
        "internet_archive": InternetArchiveProvider(),
        "chatgpt": ChatGPTProvider(),
    }
    providers: List[Provider] = []
    for name in [n.strip().lower() for n in names_csv.split(",") if n.strip()]:
        if name in mapping:
            providers.append(mapping[name])
    if not providers:
        providers = [YouTubeProvider()]
    return providers


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    os.makedirs(args.out, exist_ok=True)

    providers = _load_providers(args.providers)

    console.print(f"[bold]Searching:[/] {args.query}")
    results = aggregate_search(args.query, providers, max_results=args.max_results)

    if not results:
        console.print("[red]No results found.[/red]")
        return 1

    if args.interactive:
        _print_results(results)
        console.print("Enter a number (1..N): ", end="")
        try:
            idx = int(sys.stdin.readline().strip()) - 1
        except Exception:
            idx = -1
        if idx < 0 or idx >= len(results):
            console.print("[red]Invalid selection.[/red]")
            return 1
        chosen = results[idx]
        candidates = [chosen]
    else:
        if args.try_all:
            candidates = results
        else:
            if 0 <= args.pick_index < len(results):
                chosen = results[args.pick_index]
            else:
                chosen = results[0]
            candidates = [chosen]

    last_error = None
    for cand in candidates:
        console.print(f"[bold]Source:[/] {cand.source}")
        console.print(f"[bold]Downloading:[/] {cand.title}")
        final_path = download_audio(cand.url, args.out, audio_format=args.format)
        if final_path:
            console.print(f"[green]Saved to:[/green] {final_path}")
            return 0
        else:
            last_error = "Download failed"

    console.print("[red]All candidates failed to download.[/red]")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
