"""User links: channels the owner adds, edits or deletes inside the app, and catalog channels they hide.

Custom channels are ordinary rows (id "my-...", category "my:<group>", stream labels ["custom"]), so every list,
search and player path works unchanged. sync.py never deactivates them. Hidden catalog channels go in
hidden_channels and are filtered out by main.VISIBLE.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone

from .m3u import parse_m3u
from .normalize import name_key

DEFAULT_GROUP = "My Channels"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def list_links(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT c.id, c.name, c.logo, s.url, k.name AS grp FROM channels c "
        "JOIN streams s ON s.channel_id=c.id LEFT JOIN channel_categories cc ON cc.channel_id=c.id "
        "LEFT JOIN categories k ON k.id=cc.category_id WHERE c.id LIKE 'my-%' ORDER BY k.name, c.name COLLATE NOCASE")
    return [{"id": r["id"], "name": r["name"], "url": r["url"], "group": r["grp"] or DEFAULT_GROUP, "logo": r["logo"]} for r in rows]


def save_link(conn: sqlite3.Connection, name: str, url: str, group: str = "", logo: str | None = None,
              id: str | None = None, commit: bool = True) -> dict:
    name, url, group = name.strip(), url.strip(), (group or "").strip() or DEFAULT_GROUP
    if not name or not url.lower().startswith(("http://", "https://")):
        raise ValueError("A name and an http(s) link are needed.")
    cid = id if id and id.startswith("my-") else f"my-{uuid.uuid4().hex[:12]}"
    cat, now = f"my:{group.lower()}", _now()
    conn.execute("INSERT INTO categories(id,name,description) VALUES(?,?,NULL) ON CONFLICT(id) DO UPDATE SET name=excluded.name",
                 (cat, group))
    conn.execute(
        "INSERT INTO channels(id,name,name_key,alt_names,logo,search_text,first_seen,updated_at) VALUES(?,?,?,'[]',?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET name=excluded.name, name_key=excluded.name_key, logo=excluded.logo, "
        "search_text=excluded.search_text, updated_at=excluded.updated_at",
        (cid, name, name_key(name), logo or None, f"{name} {group}".lower(), now, now))
    conn.execute("DELETE FROM channel_categories WHERE channel_id=?", (cid,))
    conn.execute("INSERT INTO channel_categories VALUES(?,?)", (cid, cat))
    conn.execute("DELETE FROM streams WHERE channel_id=?", (cid,))
    conn.execute("INSERT INTO streams(channel_id,url,url_key,title,labels,active,first_seen,last_seen) VALUES(?,?,?,?,?,1,?,?)",
                 (cid, url, f"my:{cid}", name, json.dumps(["custom"]), now, now))
    if commit:
        conn.commit()
    return {"id": cid, "name": name, "url": url, "group": group, "logo": logo or None}


def delete_link(conn: sqlite3.Connection, cid: str) -> bool:
    if not cid.startswith("my-"):
        return False
    with conn:
        n = conn.execute("DELETE FROM channels WHERE id=?", (cid,)).rowcount
        conn.execute("DELETE FROM categories WHERE id LIKE 'my:%' AND id NOT IN (SELECT category_id FROM channel_categories)")
    return n > 0


def import_m3u(conn: sqlite3.Connection, text: str, group: str = "") -> int:
    entries = [e for e in parse_m3u(text).entries if e.url.lower().startswith(("http://", "https://"))]
    with conn:
        for e in entries:
            save_link(conn, e.name or e.url, e.url, group or e.attrs.get("group-title", "") or DEFAULT_GROUP, e.logo, commit=False)
    return len(entries)


def hidden(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT id, name FROM hidden_channels ORDER BY name COLLATE NOCASE")]


def set_hidden(conn: sqlite3.Connection, cid: str, name: str, hide: bool) -> None:
    with conn:
        if hide:
            conn.execute("INSERT OR REPLACE INTO hidden_channels(id,name) VALUES(?,?)", (cid, name))
        else:
            conn.execute("DELETE FROM hidden_channels WHERE id=?", (cid,))
