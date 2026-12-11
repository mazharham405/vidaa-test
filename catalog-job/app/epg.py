"""XMLTV program guide import (plain or gzip), streamed so large guides do not load into memory."""
from __future__ import annotations

import gzip
import io
import logging
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Callable, IO

import httpx

from . import config

log = logging.getLogger("mazharion.epg")


def parse_xmltv_time(s: str) -> datetime | None:
    """'20261206180000 +0100' -> aware UTC datetime. Offset optional (UTC assumed)."""
    s = (s or "").strip()
    if len(s) < 12:
        return None
    try:
        base = datetime.strptime(s[:14].ljust(14, "0"), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    off = s[14:].strip()
    tz = timezone.utc
    if len(off) == 5 and off[0] in "+-" and off[1:].isdigit():
        mins = int(off[1:3]) * 60 + int(off[3:5])
        tz = timezone(timedelta(minutes=mins if off[0] == "+" else -mins))
    return base.replace(tzinfo=tz).astimezone(timezone.utc)


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def _open(fileobj: IO[bytes]) -> IO[bytes]:
    head = fileobj.read(2)
    fileobj.seek(0)
    return gzip.GzipFile(fileobj=fileobj) if head == b"\x1f\x8b" else fileobj


def iter_programmes(fileobj: IO[bytes], wanted: Callable[[str], str | None], start_min: datetime, start_max: datetime):
    """Yield programme rows for channels that `wanted` maps to a catalog id, inside the time window."""
    for _, el in ET.iterparse(_open(fileobj), events=("end",)):
        if el.tag != "programme":
            if el.tag == "channel":
                el.clear()
            continue
        cid = wanted(el.get("channel", ""))
        start, stop = parse_xmltv_time(el.get("start", "")), parse_xmltv_time(el.get("stop", ""))
        if cid and start and start_min <= (stop or start) and start <= start_max:
            title = (el.findtext("title") or "").strip()
            if title:
                icon = el.find("icon")
                yield (cid, _iso(start), _iso(stop or start + timedelta(minutes=30)), title,
                       (el.findtext("desc") or "").strip() or None, (el.findtext("category") or "").strip() or None,
                       icon.get("src") if icon is not None else None)
        el.clear()


def make_matcher(conn: sqlite3.Connection) -> Callable[[str], str | None]:
    """Map XMLTV channel ids ('AlJazeera.qa', 'AlJazeera.qa@SD', or a stream tvg-id) to catalog channel ids."""
    ids = {r[0] for r in conn.execute("SELECT id FROM channels")}
    by_epg = {r[0]: r[1] for r in conn.execute("SELECT epg_id, channel_id FROM streams WHERE epg_id IS NOT NULL")}
    lower = {i.lower(): i for i in ids}

    def match(xid: str) -> str | None:
        if xid in by_epg:
            return by_epg[xid]
        base = xid.split("@", 1)[0]
        return base if base in ids else lower.get(base.lower())
    return match


def import_guide(conn: sqlite3.Connection, fileobj: IO[bytes], now: datetime | None = None,
                 back_h: int = 6, ahead_h: int = 48) -> dict:
    now = now or datetime.now(timezone.utc)
    rows = list(iter_programmes(fileobj, make_matcher(conn), now - timedelta(hours=back_h), now + timedelta(hours=ahead_h)))
    channels = {r[0] for r in rows}
    with conn:
        conn.executemany("DELETE FROM programmes WHERE channel_id=?", [(c,) for c in channels])
        conn.executemany("INSERT OR REPLACE INTO programmes VALUES(?,?,?,?,?,?,?)", rows)
        conn.execute("DELETE FROM programmes WHERE stop < ?", (_iso(now - timedelta(hours=back_h)),))
    return {"programmes": len(rows), "channels": len(channels)}


def guide_urls(conn: sqlite3.Connection, sources: dict) -> list[str]:
    epg = sources.get("epg", {})
    urls = list(epg.get("guides", []))
    if epg.get("use_playlist_header"):
        row = conn.execute("SELECT value FROM meta WHERE key='playlist_epg_url'").fetchone()
        if row and row[0]:
            urls += [u.strip() for u in row[0].split(",") if u.strip()]
    return list(dict.fromkeys(urls))


def refresh(conn: sqlite3.Connection, sources: dict | None = None, opener: Callable[[str], IO[bytes]] | None = None) -> dict:
    sources = sources or config.load_sources()
    win = sources.get("epg", {})
    result: dict = {"guides": [], "programmes": 0, "channels": 0}

    def http_open(url: str) -> IO[bytes]:
        tmp = tempfile.TemporaryFile()
        with httpx.stream("GET", url, timeout=config.HTTP_TIMEOUT, follow_redirects=True,
                          headers={"User-Agent": "MAZHARION-TV/1.0 (EPG import)"}) as r:
            r.raise_for_status()
            for chunk in r.iter_bytes():
                tmp.write(chunk)
        tmp.seek(0)
        return tmp

    for url in guide_urls(conn, sources):
        try:
            with (opener or http_open)(url) as f:
                r = import_guide(conn, f, back_h=win.get("window_hours_back", 6), ahead_h=win.get("window_hours_ahead", 48))
            result["guides"].append({"url": url, "ok": True, **r})
            result["programmes"] += r["programmes"]; result["channels"] += r["channels"]
        except Exception as e:  # noqa: BLE001 - one bad guide must not stop the rest
            log.warning("guide failed %s: %s", url, e)
            result["guides"].append({"url": url, "ok": False, "error": str(e)})
    return result


def now_next(conn: sqlite3.Connection, channel_id: str, now: datetime | None = None, hours: int = 12) -> dict:
    now_s = _iso(now or datetime.now(timezone.utc))
    end_s = _iso((now or datetime.now(timezone.utc)) + timedelta(hours=hours))
    rows = [dict(zip(("start", "stop", "title", "description", "category", "icon"), r)) for r in conn.execute(
        "SELECT start, stop, title, description, category, icon FROM programmes "
        "WHERE channel_id=? AND stop > ? AND start < ? ORDER BY start", (channel_id, now_s, end_s))]
    current = next((r for r in rows if r["start"] <= now_s < r["stop"]), None)
    upcoming = [r for r in rows if r["start"] > now_s]
    return {"available": bool(rows), "now": current, "next": upcoming[0] if upcoming else None, "schedule": rows}


if __name__ == "__main__":
    import json
    from .db import connect
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(refresh(connect(config.DB_PATH)), indent=2))
