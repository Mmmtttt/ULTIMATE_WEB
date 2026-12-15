from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        tmp.write(serialized)
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, path)


def find_by_id(items: list[dict[str, Any]], entity_id: str) -> dict[str, Any] | None:
    return next((item for item in items if item.get("id") == entity_id), None)


def read_reading_progress(meta_dir: Path, source: str, content_id: str) -> dict[str, Any] | None:
    """Read one progress row with an independent connection (SQLite is authoritative)."""
    import sqlite3

    db_path = Path(meta_dir) / "reading_progress.db"
    if not db_path.exists():
        return None
    conn = sqlite3.connect(str(db_path), timeout=5)
    try:
        row = conn.execute(
            "SELECT current_page, last_read_time FROM comic_progress "
            "WHERE source = ? AND content_id = ?",
            (source, content_id),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {"current_page": int(row[0]), "last_read_time": row[1]}
