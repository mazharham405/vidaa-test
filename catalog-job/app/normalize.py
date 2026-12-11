"""Normalization helpers: channel ids, names, URLs, and duplicate keys."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit

_QUALITY_RE = re.compile(r"\s*\(\d{3,4}[pi]\)")
_LABEL_RE = re.compile(r"\s*\[[^\]]*\]")
_QUALITY_RANK = {"2160p": 6, "1440p": 5, "1080p": 4, "1080i": 4, "720p": 3, "576p": 2, "576i": 2, "480p": 1, "480i": 1}


def split_tvg_id(tvg_id: str) -> tuple[str | None, str | None]:
    """'AlJazeera.qa@SD' -> ('AlJazeera.qa', 'SD'). Empty -> (None, None)."""
    tvg_id = (tvg_id or "").strip()
    if not tvg_id:
        return None, None
    channel, _, feed = tvg_id.partition("@")
    return channel or None, feed or None


def country_from_channel_id(channel_id: str | None) -> str | None:
    if not channel_id or "." not in channel_id:
        return None
    suffix = channel_id.rsplit(".", 1)[1]
    return suffix.upper() if re.fullmatch(r"[a-z]{2}", suffix) else None


def clean_name(name: str) -> str:
    """Strip quality and label markers: 'Al Jazeera (1080p) [Geo-blocked]' -> 'Al Jazeera'."""
    name = _LABEL_RE.sub("", _QUALITY_RE.sub("", name or ""))
    return re.sub(r"\s+", " ", name).strip()


def name_key(name: str) -> str:
    """Accent/case/punctuation insensitive key for duplicate detection."""
    s = unicodedata.normalize("NFKD", clean_name(name)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(hd|fhd|uhd|sd|4k|tv)\b", " ", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def normalize_url(url: str) -> str:
    """Canonical form for de-duplicating streams: lowercase scheme/host, drop default ports and fragments."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    port = parts.port
    if port and not ((parts.scheme == "http" and port == 80) or (parts.scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    if parts.username:
        host = f"{parts.username}{':' + parts.password if parts.password else ''}@{host}"
    return urlunsplit((parts.scheme.lower(), host, parts.path or "/", parts.query, ""))


def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "channel"


def quality_rank(q: str | None) -> int:
    return _QUALITY_RANK.get((q or "").lower(), 0)


def category_id(label: str) -> str:
    return slugify(label).replace("-", "")
