"""Runtime configuration. Stream and source URLs are never hardcoded in code: they come from config/sources.json."""
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SOURCES_FILE = Path(os.environ.get("MAZHARION_SOURCES", BASE_DIR / "config" / "sources.json"))
DB_PATH = Path(os.environ.get("MAZHARION_DB", BASE_DIR / "data" / "mazharion.db"))
FRONTEND_DIST = Path(os.environ.get("MAZHARION_FRONTEND", BASE_DIR.parent / "frontend" / "dist"))
HTTP_TIMEOUT = float(os.environ.get("MAZHARION_HTTP_TIMEOUT", "60"))
INCLUDE_NSFW = os.environ.get("MAZHARION_INCLUDE_NSFW", "0") == "1"


def load_sources(path: Path | None = None) -> dict:
    with open(path or SOURCES_FILE, encoding="utf-8") as f:
        return json.load(f)
