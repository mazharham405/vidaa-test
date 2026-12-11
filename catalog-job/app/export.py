"""Export the catalog as one static JSON file for server-less clients (Android app, static hosting).

    python -m app.export ../frontend/public/catalog.json
Upload the same file to https://mazharion.com/mazharion-catalog.json to update installed apps.
"""
from __future__ import annotations

import gzip
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import config
from .db import connect

FORMAT = 1


def build(conn, include_nsfw: bool = config.INCLUDE_NSFW) -> dict:
    nsfw = "" if include_nsfw else "AND c.is_nsfw = 0"
    streams: dict[str, list] = {}
    for s in conn.execute("SELECT id, channel_id, url, quality, feed, labels, user_agent, referrer FROM streams WHERE active=1 ORDER BY id"):
        streams.setdefault(s["channel_id"], []).append(
            [s["id"], s["url"], s["quality"], s["feed"], json.loads(s["labels"] or "[]"), s["user_agent"], s["referrer"]])
    langs: dict[str, list] = {}
    for r in conn.execute("SELECT channel_id, language_code FROM channel_languages"):
        langs.setdefault(r[0], []).append(r[1])
    cats: dict[str, list] = {}
    for r in conn.execute("SELECT channel_id, category_id FROM channel_categories"):
        cats.setdefault(r[0], []).append(r[1])

    channels = []
    for c in conn.execute(f"SELECT * FROM channels c WHERE 1=1 {nsfw} AND c.id NOT IN (SELECT id FROM hidden_channels) ORDER BY name COLLATE NOCASE"):
        if c["id"] not in streams:
            continue
        alt = json.loads(c["alt_names"] or "[]")
        row = {"i": c["id"], "n": c["name"], "c": c["country"], "g": langs.get(c["id"], []), "t": cats.get(c["id"], []),
               "s": streams[c["id"]], "f": c["first_seen"][:10]}
        for k, v in (("l", c["logo"]), ("k", c["network"]), ("w", c["website"]), ("a", alt)):
            if v:
                row[k] = v
        channels.append(row)

    used_c = {ch["c"] for ch in channels if ch["c"]}
    used_l = {l for ch in channels for l in ch["g"]}
    used_t = {t for ch in channels for t in ch["t"]}
    return {
        "format": FORMAT,
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "countries": [[r[0], r[1], r[2]] for r in conn.execute("SELECT code, name, flag FROM countries ORDER BY name") if r[0] in used_c],
        "languages": [[r[0], r[1]] for r in conn.execute("SELECT code, name FROM languages ORDER BY name") if r[0] in used_l],
        "categories": [[r[0], r[1], r[2]] for r in conn.execute("SELECT id, name, description FROM categories ORDER BY name") if r[0] in used_t],
        "channels": channels,
    }


def write(data: dict, out: Path) -> dict:
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    out.write_bytes(raw)
    return {"file": str(out), "channels": len(data["channels"]), "bytes": len(raw), "gzip_bytes": len(gzip.compress(raw))}


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "catalog.json")
    print(json.dumps(write(build(connect(config.DB_PATH)), out), indent=2))
