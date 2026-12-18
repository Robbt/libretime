"""Resolve playlist-wrapped stream URLs to a relayable stream URL.

Users paste ``.m3u``/``.pls``/``.xspf`` wrapper URLs into the webstream
form, but ``input.http`` GETs its URL expecting audio and no Liquidsoap
build resolves playlists at request level either (verified: 2.1.3 hands
the downloaded playlist to the audio decoders, ``text/plain`` rejected;
2.4.0 detects ``audio/x-mpegurl`` and fails the same way). So playout
resolves the wrapper to its first entry when building the event, and
``input.http`` keeps doing what it is good at: relaying.

The resolver never breaks a working station: URLs whose body is not a
playlist (some servers stream audio directly on the ``.m3u`` path -
see #2938), unparseable or HLS-segment playlists, and network failures
all pass the original URL through, exactly today's behavior.
"""

import logging
import re
from time import monotonic
from urllib.parse import urljoin

import requests

logger = logging.getLogger(__name__)

PLAYLIST_SUFFIXES = (".m3u", ".m3u8", ".pls", ".xspf")
PLAYLIST_TYPES = (
    "audio/x-mpegurl",
    "audio/mpegurl",
    "application/x-mpegurl",
    "application/vnd.apple.mpegurl",
    "audio/x-scpls",
    "application/x-scpls",
    "application/xspf+xml",
)

_TIMEOUT = (2, 3)
_MAX_BYTES = 65536
_MAX_DEPTH = 2
_TTL = 60.0

_cache: dict[str, tuple[float, str]] = {}
_last_good: dict[str, str] = {}


def clear_cache(keep_last_good: bool = False) -> None:
    """Drop resolution cache (test hook; also useful after config edits)."""
    _cache.clear()
    if not keep_last_good:
        _last_good.clear()


def resolve_stream_url(url: str, _depth: int = 0) -> str:
    """Return a URL ``input.http`` can relay for the given stream URL.

    Non-playlist URLs are returned untouched without network access.
    Playlist URLs are fetched (bounded by size and time) and reduced to
    their first entry; any failure falls back to the last known good
    resolution, then to the original URL.
    """
    if not url.lower().split("?", 1)[0].endswith(PLAYLIST_SUFFIXES):
        return url

    cached = _cache.get(url)
    if cached and cached[0] > monotonic():
        return cached[1]

    resolved = _resolve_once(url, _depth)

    if resolved is None:
        # Fetch/parse failed: prefer the last entry that worked over the
        # wrapper that demonstrably does not play.
        resolved = _last_good.get(url, url)
    else:
        _last_good[url] = resolved

    _cache[url] = (monotonic() + _TTL, resolved)
    return resolved


def _resolve_once(url: str, depth: int = 0) -> str | None:
    try:
        with requests.get(
            url,
            headers={"User-Agent": "LibreTime playout (playlist probe)"},
            timeout=_TIMEOUT,
            stream=True,
        ) as response:
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").split(";")[0]
            content_type = content_type.strip().lower()
            # Bounded read: playlists are tiny; never slurp a live stream.
            try:
                body = response.raw.read(_MAX_BYTES, decode_content=True)
            except TypeError:  # transports whose raw lacks urllib3's kwarg
                body = response.raw.read(_MAX_BYTES)
    except (requests.RequestException, OSError) as exc:
        logger.warning("Could not fetch stream playlist %s: %s", url, exc)
        return None

    if content_type not in PLAYLIST_TYPES and content_type.startswith(
        ("audio/", "video/")
    ):
        # Server answers the wrapper URL with real audio - the "it used to
        # work" case (#2938); hand it straight to the relay unchanged.
        return url

    looks_like_playlist = content_type in PLAYLIST_TYPES or body.startswith(
        (b"#EXTM3U", b"#EXTM3U8", b"[playlist]", b"<?xml")
    )
    if not looks_like_playlist:
        # Unknown bytes at a playlist-looking URL: today's behavior wins.
        return url

    text = body.decode("utf-8", errors="ignore")
    entry = _first_entry(url, content_type, text)

    if entry is None:
        logger.info("No usable entry in stream playlist %s", url)
        return None

    # Unwrap one more layer of classic wrappers only: an m3u8 variant entry
    # is HLS, which input.http cannot relay either way - returning it keeps
    # today's observable behavior instead of hiding it behind a second hop.
    nested_wrappers = (".m3u", ".pls", ".xspf")
    if depth < _MAX_DEPTH and entry.lower().split("?", 1)[0].endswith(nested_wrappers):
        nested = _resolve_once(entry, depth + 1)
        return entry if nested is None else nested
    return entry


def _first_entry(url: str, content_type: str, text: str) -> str | None:
    """First relayable entry of a playlist body, or None to pass through."""
    head = text.lstrip()
    if head.startswith("[playlist]") or content_type.endswith("scpls"):
        entry = _match_first(r"^File1\s*=\s*(\S+)\s*$", text) or _match_first(
            r"^File\d+\s*=\s*(\S+)\s*$", text
        )
    elif "<playlist" in head[:200] or content_type.endswith("xspf"):
        # tiny xpath: first <location> wins, no external dependency
        entry = _match_first(r"<location>\s*(\S+?)\s*</location>", text)
    else:
        entry = _m3u_entry(text)

    return urljoin(url, entry) if entry else None


def _match_first(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
    return match.group(1) if match else None


def _m3u_entry(text: str) -> str | None:
    lines = [line.strip() for line in text.splitlines()]
    meaningful = [line for line in lines if line and not line.startswith("#")]

    if not meaningful:
        return None

    if any(line.upper().startswith("#EXT-X-STREAM-INF") for line in lines):
        # HLS variant list: first variant URL after the tag
        return _first_after_tag(lines, "#EXT-X-STREAM-INF")

    if any(line.upper().startswith("#EXTINF") for line in lines):
        # HLS media playlist (segments): not a relayable live source
        return None

    return meaningful[0]


def _first_after_tag(lines: list[str], tag: str) -> str | None:
    for index, line in enumerate(lines):
        if line.upper().startswith(tag):
            for candidate in lines[index + 1 :]:
                if candidate and not candidate.startswith("#"):
                    return candidate
    return None
