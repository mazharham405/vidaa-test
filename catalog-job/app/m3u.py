"""M3U / M3U8 playlist parser and validator."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_ATTR_RE = re.compile(r'([A-Za-z0-9_-]+)="([^"]*)"')
_QUALITY_RE = re.compile(r"\((\d{3,4}[pi])\)")
_LABEL_RE = re.compile(r"\[([^\]]+)\]")


@dataclass
class M3UEntry:
    name: str
    url: str
    attrs: dict[str, str] = field(default_factory=dict)
    duration: str = "-1"
    user_agent: str | None = None
    referrer: str | None = None
    line: int = 0

    @property
    def tvg_id(self) -> str:
        return self.attrs.get("tvg-id", "").strip()

    @property
    def logo(self) -> str | None:
        return self.attrs.get("tvg-logo", "").strip() or None

    @property
    def groups(self) -> list[str]:
        raw = self.attrs.get("group-title", "")
        return [g.strip() for g in raw.split(";") if g.strip()]

    @property
    def countries(self) -> list[str]:
        raw = self.attrs.get("tvg-country", "")
        return [c.strip().upper() for c in re.split(r"[;,]", raw) if c.strip()]

    @property
    def languages(self) -> list[str]:
        raw = self.attrs.get("tvg-language", "")
        return [c.strip() for c in re.split(r"[;,]", raw) if c.strip()]

    @property
    def quality(self) -> str | None:
        m = _QUALITY_RE.search(self.name)
        return m.group(1) if m else None

    @property
    def labels(self) -> list[str]:
        return _LABEL_RE.findall(self.name)


@dataclass
class ParseResult:
    entries: list[M3UEntry]
    header: dict[str, str]
    errors: list[str]
    valid: bool


def _split_extinf(body: str) -> tuple[str, str]:
    """Split '#EXTINF:' body into (attribute part, title), honoring commas inside quotes."""
    in_quote = False
    for i, ch in enumerate(body):
        if ch == '"':
            in_quote = not in_quote
        elif ch == "," and not in_quote:
            return body[:i], body[i + 1 :]
    return body, ""


def parse_m3u(text: str) -> ParseResult:
    errors: list[str] = []
    entries: list[M3UEntry] = []
    header: dict[str, str] = {}
    lines = text.lstrip("﻿").splitlines()

    first = next((i for i, l in enumerate(lines) if l.strip()), None)
    if first is None:
        return ParseResult([], {}, ["empty playlist"], False)
    if not lines[first].strip().startswith("#EXTM3U"):
        errors.append(f"line {first + 1}: missing #EXTM3U header")
    else:
        header = dict(_ATTR_RE.findall(lines[first]))

    pending: M3UEntry | None = None
    for idx, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith("#EXTM3U"):
            continue
        if line.startswith("#EXTINF:"):
            if pending is not None:
                errors.append(f"line {pending.line}: #EXTINF without stream URL")
            attr_part, title = _split_extinf(line[len("#EXTINF:") :])
            duration = attr_part.split(" ", 1)[0].strip()
            attrs = {k.lower(): v for k, v in _ATTR_RE.findall(attr_part)}
            pending = M3UEntry(name=title.strip(), url="", attrs=attrs, duration=duration, line=idx)
            pending.user_agent = attrs.get("http-user-agent") or None
            pending.referrer = attrs.get("http-referrer") or None
        elif line.startswith("#EXTVLCOPT:"):
            if pending is None:
                continue
            key, _, val = line[len("#EXTVLCOPT:") :].partition("=")
            key = key.strip().lower()
            if key == "http-user-agent":
                pending.user_agent = val.strip() or None
            elif key == "http-referrer":
                pending.referrer = val.strip() or None
        elif line.startswith("#"):
            continue
        else:
            if pending is None:
                errors.append(f"line {idx}: stream URL without #EXTINF")
                continue
            if not re.match(r"^(https?|rtmp|rtsp|udp|rtp)://", line, re.I):
                errors.append(f"line {idx}: unsupported or invalid URL")
                pending = None
                continue
            if not pending.name:
                errors.append(f"line {pending.line}: entry without title")
            pending.url = line
            entries.append(pending)
            pending = None
    if pending is not None:
        errors.append(f"line {pending.line}: #EXTINF without stream URL")
    return ParseResult(entries, header, errors, valid=not any("missing #EXTM3U" in e for e in errors))
