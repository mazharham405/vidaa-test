"""Remove dead streams from a static catalog (Android / Google TV / VIDAA / iPhone builds).

    python -m app.prune ..\\mobile\\catalog.json            (writes the file in place, keeps catalog.full.json)
Every stream is probed with the same polite checks as health.py. A stream is dropped when it answers with an
error, a non-playlist page, no connection, or times out twice. A channel with no stream left is dropped.
Run it on the machine (and network) the TV uses: a stream blocked by country looks dead from elsewhere.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .health import HostGate, check_one

DEAD = {"http_error", "invalid", "unreachable", "unsupported"}


async def probe(streams: list[dict], concurrency: int, timeout: float) -> dict[int, str]:
    gate, cap, out, done = HostGate(2, 0.3), asyncio.Semaphore(concurrency), {}, [0]
    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=concurrency)) as client:
        async def task(s):
            async with cap:
                r = await gate(urlsplit(s["url"]).hostname or "", lambda: check_one(client, s, timeout))
                if r["check_status"] == "timeout":  # slow servers get one more, longer try
                    r = await gate(urlsplit(s["url"]).hostname or "", lambda: check_one(client, s, timeout * 2))
                out[s["id"]] = r["check_status"]
                done[0] += 1
                if done[0] % 250 == 0:
                    print(f"  checked {done[0]:,}/{len(streams):,}", flush=True)
        await asyncio.gather(*(task(s) for s in streams))
    return out


def prune(cat: dict, status: dict[int, str]) -> tuple[dict, list[str]]:
    kept, removed = [], []
    for c in cat["channels"]:
        c["s"] = [s for s in c["s"] if status.get(s[0], "ok") not in DEAD and status.get(s[0]) != "timeout"]
        (kept if c["s"] else removed).append(c)
    return {**cat, "channels": kept}, [f'{c["i"]}\t{c["n"]}' for c in removed]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("catalog", type=Path)
    ap.add_argument("--concurrency", type=int, default=32)
    ap.add_argument("--timeout", type=float, default=8.0)
    a = ap.parse_args(argv)
    full = a.catalog.with_name("catalog.full.json")
    if not full.exists():
        shutil.copyfile(a.catalog, full)  # always prune from the untouched list, so a stream that comes back returns
    cat = json.loads(full.read_text(encoding="utf-8"))
    streams = [{"id": s[0], "url": s[1], "user_agent": s[5], "referrer": s[6]} for c in cat["channels"] for s in c["s"]]
    print(f"Checking {len(streams):,} streams of {len(cat['channels']):,} channels...", flush=True)
    status = asyncio.run(probe(streams, a.concurrency, a.timeout))
    new, removed = prune(cat, status)
    a.catalog.write_text(json.dumps(new, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    a.catalog.with_name("dead-channels.txt").write_text("\n".join(removed) + "\n", encoding="utf-8")
    print(f"Kept {len(new['channels']):,} channels, removed {len(removed):,} (list: dead-channels.txt).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
