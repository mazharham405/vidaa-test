"""IPTV-org importer: download metadata and playlists, normalize, de-duplicate, upsert."""
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable

import httpx

from . import config
from .m3u import M3UEntry, parse_m3u
from .normalize import (
    category_id, clean_name, country_from_channel_id, name_key, normalize_url,
    quality_rank, slugify, split_tvg_id,
)

log = logging.getLogger("mazharion.sync")
Fetcher = Callable[[list[str]], str]


def http_fetch(urls: list[str]) -> str:
    """Try each mirror in order; return the first successful body."""
    last: Exception | None = None
    with httpx.Client(timeout=config.HTTP_TIMEOUT, follow_redirects=True) as client:
        for url in urls:
            try:
                r = client.get(url)
                r.raise_for_status()
                return r.text
            except Exception as e:  # noqa: BLE001 - try next mirror
                log.warning("fetch failed %s: %s", url, e)
                last = e
    raise RuntimeError(f"all mirrors failed: {urls}: {last}")


@dataclass
class Metadata:
    channels: dict[str, dict] = field(default_factory=dict)
    feeds: dict[tuple[str, str], dict] = field(default_factory=dict)
    main_feed: dict[str, dict] = field(default_factory=dict)
    logos: dict[str, str] = field(default_factory=dict)
    countries: dict[str, dict] = field(default_factory=dict)
    languages: dict[str, str] = field(default_factory=dict)
    categories: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def from_raw(cls, channels, feeds, logos, countries, languages, categories) -> "Metadata":
        m = cls()
        m.channels = {c["id"]: c for c in channels}
        for f in feeds:
            m.feeds[(f["channel"], f["id"])] = f
            if f.get("is_main"):
                m.main_feed[f["channel"]] = f
        for lg in logos:  # prefer channel-level, in-use logos
            ch = lg.get("channel")
            if not ch or not lg.get("url"):
                continue
            if lg.get("feed") is None and lg.get("in_use", True):
                m.logos.setdefault(ch, lg["url"])
        for lg in logos:
            if lg.get("channel") and lg.get("url"):
                m.logos.setdefault(lg["channel"], lg["url"])
        m.countries = {c["code"].upper(): c for c in countries}
        m.languages = {l["code"]: l["name"] for l in languages}
        m.categories = {c["id"]: c for c in categories}
        return m


@dataclass
class ChannelRec:
    id: str
    name: str
    country: str | None
    logo: str | None = None
    alt_names: list[str] = field(default_factory=list)
    network: str | None = None
    website: str | None = None
    is_nsfw: bool = False
    closed: str | None = None
    in_api: bool = False
    languages: set[str] = field(default_factory=set)
    categories: set[str] = field(default_factory=set)


@dataclass
class StreamRec:
    channel_id: str
    url: str
    url_key: str
    title: str
    feed: str | None
    epg_id: str | None
    quality: str | None
    labels: list[str]
    user_agent: str | None
    referrer: str | None


@dataclass
class Catalog:
    channels: dict[str, ChannelRec]
    streams: list[StreamRec]
    stats: dict


def _group_map(entries: Iterable[M3UEntry], name_to_code: dict[str, str]) -> dict[str, set[str]]:
    """url_key -> codes, from a playlist grouped by country or language name."""
    out: dict[str, set[str]] = {}
    for e in entries:
        for g in e.groups:
            code = name_to_code.get(g.lower())
            if code:
                out.setdefault(normalize_url(e.url), set()).add(code)
    return out


def build_catalog(
    meta: Metadata,
    main: list[M3UEntry],
    by_country: list[M3UEntry] | None = None,
    by_language: list[M3UEntry] | None = None,
    include_nsfw: bool = False,
) -> Catalog:
    country_names = {c["name"].lower(): code for code, c in meta.countries.items()}
    lang_names: dict[str, str] = {}
    for code, name in meta.languages.items():
        lang_names.setdefault(name.lower(), code)
    cat_names = {c["name"].lower(): cid for cid, c in meta.categories.items()}
    url_country = _group_map(by_country or [], country_names)
    url_lang = _group_map(by_language or [], lang_names)

    channels: dict[str, ChannelRec] = {}
    by_namekey: dict[tuple[str, str | None], str] = {}
    streams: list[StreamRec] = []
    seen_urls: set[str] = set()
    stats = {"entries": len(main), "duplicate_streams": 0, "merged_by_name": 0,
             "nsfw_skipped": 0, "without_tvg_id": 0, "unknown_tvg_id": 0}

    for e in main:
        key = normalize_url(e.url)
        if key in seen_urls:
            stats["duplicate_streams"] += 1
            continue
        ch_id, feed = split_tvg_id(e.tvg_id)
        cm = meta.channels.get(ch_id) if ch_id else None
        if cm and cm.get("is_nsfw") and not include_nsfw:
            stats["nsfw_skipped"] += 1
            continue
        seen_urls.add(key)

        if cm:
            rec = channels.get(ch_id)
            if rec is None:
                rec = ChannelRec(
                    id=ch_id, name=cm["name"], country=(cm.get("country") or "").upper() or None,
                    alt_names=cm.get("alt_names") or [], network=cm.get("network"),
                    website=cm.get("website"), is_nsfw=bool(cm.get("is_nsfw")),
                    closed=cm.get("closed"), in_api=True,
                    categories={c for c in (cm.get("categories") or []) if c in meta.categories},
                )
            fm = meta.feeds.get((ch_id, feed)) if feed else None
            fm = fm or meta.main_feed.get(ch_id)
            if fm:
                rec.languages.update(fm.get("languages") or [])
        else:
            if ch_id:
                stats["unknown_tvg_id"] += 1
            else:
                stats["without_tvg_id"] += 1
            country = country_from_channel_id(ch_id)
            if not country:
                codes = sorted(url_country.get(key, set()) | set(e.countries))
                country = codes[0] if len(codes) == 1 else None
            nk = name_key(e.name)
            existing = by_namekey.get((nk, country))
            if existing and existing in channels:
                rec = channels[existing]
                stats["merged_by_name"] += 1
            else:
                rid = ch_id or f"x.{slugify(clean_name(e.name))}.{(country or 'int').lower()}"
                rec = channels.get(rid) or ChannelRec(id=rid, name=clean_name(e.name) or e.name, country=country)
        # enrichment fallbacks for anything metadata did not provide
        if not rec.languages:
            rec.languages.update(url_lang.get(key, set()))
            rec.languages.update(l for l in e.languages if l in meta.languages)
        if not rec.categories:
            for g in e.groups:
                cid = cat_names.get(g.lower()) or (category_id(g) if category_id(g) in meta.categories else None)
                if cid:
                    rec.categories.add(cid)
        if not rec.logo:
            rec.logo = e.logo or meta.logos.get(rec.id)
        channels[rec.id] = rec
        by_namekey.setdefault((name_key(rec.name), rec.country), rec.id)

        streams.append(StreamRec(
            channel_id=rec.id, url=e.url.strip(), url_key=key, title=e.name, feed=feed,
            epg_id=e.tvg_id or None, quality=e.quality, labels=e.labels,
            user_agent=e.user_agent, referrer=e.referrer,
        ))

    stats["channels"] = len(channels)
    stats["streams"] = len(streams)
    return Catalog(channels, streams, stats)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _search_text(rec: ChannelRec, meta: Metadata) -> str:
    parts = [rec.name, *rec.alt_names, rec.network or ""]
    if rec.country and rec.country in meta.countries:
        parts.append(meta.countries[rec.country]["name"])
    parts += [meta.languages.get(l, l) for l in rec.languages]
    parts += [meta.categories[c]["name"] for c in rec.categories if c in meta.categories]
    return " ".join(p for p in parts if p).lower()


def apply_catalog(conn: sqlite3.Connection, meta: Metadata, cat: Catalog) -> dict:
    """Upsert everything in one transaction. Re-running never duplicates rows."""
    now = _now()
    stats = dict(cat.stats)
    with conn:
        conn.executemany(
            "INSERT INTO countries(code,name,flag) VALUES(?,?,?) "
            "ON CONFLICT(code) DO UPDATE SET name=excluded.name, flag=excluded.flag",
            [(c, v["name"], v.get("flag")) for c, v in meta.countries.items()])
        conn.executemany(
            "INSERT INTO languages(code,name) VALUES(?,?) ON CONFLICT(code) DO UPDATE SET name=excluded.name",
            list(meta.languages.items()))
        conn.executemany(
            "INSERT INTO categories(id,name,description) VALUES(?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, description=excluded.description",
            [(k, v["name"], v.get("description")) for k, v in meta.categories.items()])

        before_channels = conn.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
        before_streams = conn.execute("SELECT COUNT(*) FROM streams").fetchone()[0]
        for rec in cat.channels.values():
            conn.execute(
                """INSERT INTO channels(id,name,name_key,alt_names,country,network,website,logo,is_nsfw,closed,in_api,
                                        search_text,first_seen,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name, name_key=excluded.name_key,
                     alt_names=excluded.alt_names, country=excluded.country, network=excluded.network,
                     website=excluded.website, logo=COALESCE(excluded.logo, channels.logo),
                     is_nsfw=excluded.is_nsfw, closed=excluded.closed, in_api=excluded.in_api,
                     search_text=excluded.search_text, updated_at=excluded.updated_at""",
                (rec.id, rec.name, name_key(rec.name), json.dumps(rec.alt_names), rec.country, rec.network,
                 rec.website, rec.logo, int(rec.is_nsfw), rec.closed, int(rec.in_api),
                 _search_text(rec, meta), now, now))
            conn.execute("DELETE FROM channel_languages WHERE channel_id=?", (rec.id,))
            conn.executemany("INSERT OR IGNORE INTO channel_languages VALUES(?,?)",
                             [(rec.id, l) for l in sorted(rec.languages)])
            conn.execute("DELETE FROM channel_categories WHERE channel_id=?", (rec.id,))
            conn.executemany("INSERT OR IGNORE INTO channel_categories VALUES(?,?)",
                             [(rec.id, c) for c in sorted(rec.categories)])
        for s in cat.streams:
            conn.execute(
                """INSERT INTO streams(channel_id,url,url_key,title,feed,epg_id,quality,labels,user_agent,referrer,
                                       active,first_seen,last_seen)
                   VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?)
                   ON CONFLICT(url_key) DO UPDATE SET channel_id=excluded.channel_id, url=excluded.url,
                     title=excluded.title, feed=excluded.feed, epg_id=excluded.epg_id, quality=excluded.quality,
                     labels=excluded.labels, user_agent=excluded.user_agent, referrer=excluded.referrer,
                     active=1, last_seen=excluded.last_seen""",
                (s.channel_id, s.url, s.url_key, s.title, s.feed, s.epg_id, s.quality, json.dumps(s.labels),
                 s.user_agent, s.referrer, now, now))
        # streams that disappeared upstream are kept but deactivated
        stats["streams_deactivated"] = conn.execute(
            "UPDATE streams SET active=0 WHERE last_seen<>? AND active=1 AND channel_id NOT LIKE 'my-%'", (now,)).rowcount
        stats["channels_added"] = conn.execute("SELECT COUNT(*) FROM channels").fetchone()[0] - before_channels
        stats["streams_added"] = conn.execute("SELECT COUNT(*) FROM streams").fetchone()[0] - before_streams
    return stats


def run_sync(conn: sqlite3.Connection, fetch: Fetcher = http_fetch, sources: dict | None = None,
             include_nsfw: bool | None = None) -> dict:
    sources = sources or config.load_sources()
    include_nsfw = config.INCLUDE_NSFW if include_nsfw is None else include_nsfw
    run_id = conn.execute("INSERT INTO sync_runs(started_at,status) VALUES(?, 'running')", (_now(),)).lastrowid
    conn.commit()
    try:
        md = sources["metadata"]
        meta = Metadata.from_raw(*(json.loads(fetch(md[k])) for k in
                                   ("channels", "feeds", "logos", "countries", "languages", "categories")))
        pl = sources["playlists"]
        parsed = {k: parse_m3u(fetch(pl[k])) for k in ("main", "country", "language") if k in pl}
        if not parsed["main"].valid:
            raise ValueError(f"main playlist invalid: {parsed['main'].errors[:3]}")
        main = list(parsed["main"].entries)
        for extra in sources.get("extra_playlists", []):
            res = parse_m3u(fetch(extra if isinstance(extra, list) else [extra]))
            if res.valid:
                main += res.entries
        cat = build_catalog(meta, main, parsed.get("country", None) and parsed["country"].entries,
                            parsed.get("language", None) and parsed["language"].entries, include_nsfw)
        stats = apply_catalog(conn, meta, cat)
        epg_url = parsed["main"].header.get("x-tvg-url") or parsed["main"].header.get("url-tvg")
        conn.execute("INSERT INTO meta(key,value) VALUES('playlist_epg_url',?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (epg_url or "",))
        stats["playlist_errors"] = sum(len(p.errors) for p in parsed.values())
        conn.execute("UPDATE sync_runs SET finished_at=?, status='ok', stats=? WHERE id=?",
                     (_now(), json.dumps(stats), run_id))
        conn.commit()
        return stats
    except Exception as e:
        conn.rollback()
        conn.execute("UPDATE sync_runs SET finished_at=?, status='error', error=? WHERE id=?",
                     (_now(), str(e), run_id))
        conn.commit()
        raise


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    from .db import connect
    print(json.dumps(run_sync(connect(config.DB_PATH)), indent=2))
