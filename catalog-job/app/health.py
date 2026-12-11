"""Stream health checks.

Three states are tracked separately and never merged:
  * playlist   - the stream is still listed upstream (streams.active, set by sync)
  * reachable  - this server fetched the URL and got a valid playlist/media response (streams.check_status)
  * playback   - a real browser played it, reported by the player (streams.play_status)
Checks are polite: global concurrency cap, per-host cap, minimum spacing per host, short timeouts, small reads,
and recently checked streams are skipped.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("mazharion.health")
UA = "MAZHARION-TV/1.0 (stream health check)"
PROBE_ORIGIN = "http://localhost"
MAX_BYTES = 64 * 1024
FAIL_STATES = ("http_error", "invalid", "timeout", "unreachable", "unsupported")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def classify(url: str, status: int, headers: httpx.Headers, body: bytes) -> str:
    if not 200 <= status < 300:
        return "http_error"
    ctype = headers.get("content-type", "").lower()
    text = body.lstrip()[:16]
    if text.startswith(b"#EXTM3U"):
        return "ok"
    if any(t in ctype for t in ("video/", "audio/", "mp2t", "octet-stream")) and not text.startswith(b"<"):
        return "ok"
    return "invalid"


async def check_one(client: httpx.AsyncClient, s: dict, timeout: float = 8.0) -> dict:
    url = s["url"]
    if urlsplit(url).scheme not in ("http", "https"):
        return {"check_status": "unsupported", "http_code": None, "cors_ok": None, "latency_ms": None, "check_error": "scheme"}
    headers = {"User-Agent": s.get("user_agent") or UA, "Origin": PROBE_ORIGIN, "Accept": "*/*"}
    if s.get("referrer"):
        headers["Referer"] = s["referrer"]
    t0 = time.monotonic()
    try:
        async with client.stream("GET", url, headers=headers, timeout=timeout, follow_redirects=True) as r:
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
            acao = r.headers.get("access-control-allow-origin")
            return {"check_status": classify(url, r.status_code, r.headers, body), "http_code": r.status_code,
                    "cors_ok": int(acao in ("*", PROBE_ORIGIN)), "latency_ms": int((time.monotonic() - t0) * 1000),
                    "check_error": None}
    except httpx.TimeoutException:
        return {"check_status": "timeout", "http_code": None, "cors_ok": None, "latency_ms": None, "check_error": "timeout"}
    except httpx.HTTPError as e:
        return {"check_status": "unreachable", "http_code": None, "cors_ok": None, "latency_ms": None, "check_error": type(e).__name__}


class HostGate:
    """Caps concurrent requests per host and spaces consecutive requests to the same host."""

    def __init__(self, per_host: int, interval: float):
        self.per_host, self.interval = per_host, interval
        self.sems: dict[str, asyncio.Semaphore] = {}
        self.last: dict[str, float] = {}
        self.active: dict[str, int] = {}
        self.peak: dict[str, int] = {}

    async def __call__(self, host: str, coro_fn):
        sem = self.sems.setdefault(host, asyncio.Semaphore(self.per_host))
        async with sem:
            wait = self.last.get(host, 0) + self.interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self.last[host] = time.monotonic()
            self.active[host] = self.active.get(host, 0) + 1
            self.peak[host] = max(self.peak.get(host, 0), self.active[host])
            try:
                return await coro_fn()
            finally:
                self.active[host] -= 1


def select_streams(conn: sqlite3.Connection, limit: int, stale_hours: float, channel_id: str | None = None) -> list[dict]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=stale_hours)).isoformat(timespec="seconds")
    where, args = ["active=1", "(checked_at IS NULL OR checked_at <= ?)"], [cutoff]
    if channel_id:
        where, args = ["active=1", "channel_id=?"], [channel_id]
    rows = conn.execute(f"SELECT id, url, user_agent, referrer FROM streams WHERE {' AND '.join(where)} "
                        f"ORDER BY checked_at IS NOT NULL, checked_at LIMIT ?", args + [limit]).fetchall()
    return [dict(r) for r in rows]


async def run_checks_async(conn: sqlite3.Connection, limit: int = 200, concurrency: int = 8, per_host: int = 2,
                           host_interval: float = 0.5, stale_hours: float = 12, channel_id: str | None = None,
                           transport: httpx.AsyncBaseTransport | None = None, timeout: float = 8.0) -> dict:
    streams = select_streams(conn, limit, stale_hours, channel_id)
    gate, cap = HostGate(per_host, host_interval), asyncio.Semaphore(concurrency)
    results: dict[int, dict] = {}
    async with httpx.AsyncClient(transport=transport, limits=httpx.Limits(max_connections=concurrency)) as client:
        async def task(s):
            async with cap:
                results[s["id"]] = await gate(urlsplit(s["url"]).hostname or "", lambda: check_one(client, s, timeout))
        await asyncio.gather(*(task(s) for s in streams))
    now = _now()
    with conn:
        conn.executemany(
            "UPDATE streams SET check_status=:check_status, http_code=:http_code, cors_ok=:cors_ok, "
            "latency_ms=:latency_ms, check_error=:check_error, checked_at=:now WHERE id=:id",
            [{**r, "id": i, "now": now} for i, r in results.items()])
    summary: dict = {"checked": len(results)}
    for r in results.values():
        summary[r["check_status"]] = summary.get(r["check_status"], 0) + 1
    summary["peak_per_host"] = max(gate.peak.values(), default=0)
    return summary


def run_checks(conn: sqlite3.Connection, **kw) -> dict:
    return asyncio.run(run_checks_async(conn, **kw))


def record_playback(conn: sqlite3.Connection, stream_id: int, ok: bool, error: str | None = None) -> bool:
    with conn:
        n = conn.execute("UPDATE streams SET play_status=?, play_error=?, played_at=? WHERE id=?",
                         ("ok" if ok else "failed", None if ok else (error or "unknown")[:60], _now(), stream_id)).rowcount
    return n == 1


if __name__ == "__main__":
    import json
    from . import config
    from .db import connect
    ap = argparse.ArgumentParser(description="Check stream reachability politely.")
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--per-host", type=int, default=2)
    ap.add_argument("--host-interval", type=float, default=0.5)
    ap.add_argument("--stale-hours", type=float, default=12)
    ap.add_argument("--channel")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(run_checks(connect(config.DB_PATH), limit=a.limit, concurrency=a.concurrency, per_host=a.per_host,
                                host_interval=a.host_interval, stale_hours=a.stale_hours, channel_id=a.channel), indent=2))
