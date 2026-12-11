"""Persistencia SQLite para VODs, partidas, clipes e economia de tokens."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def compute_vod_id(source: str | Path) -> str:
    """Gera um ID deterministico curto a partir do caminho/URL do VOD."""
    raw = str(Path(source).resolve()) if Path(source).exists() else str(source)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


@contextmanager
def _connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(db_path: Path) -> None:
    """Cria as tabelas do banco caso ainda nao existam."""
    with _connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS vods (
                vod_id TEXT PRIMARY KEY,
                source_path TEXT NOT NULL,
                title TEXT,
                game TEXT DEFAULT 'auto',
                duration_sec REAL DEFAULT 0.0,
                width INTEGER DEFAULT 1920,
                height INTEGER DEFAULT 1080,
                fps REAL DEFAULT 30.0,
                layout_json TEXT,
                dead_time_json TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS matches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vod_id TEXT NOT NULL,
                match_index INTEGER NOT NULL,
                game TEXT,
                start_sec REAL NOT NULL,
                end_sec REAL NOT NULL,
                label TEXT,
                confidence REAL DEFAULT 1.0,
                exported_path TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS clips (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vod_id TEXT NOT NULL,
                match_id INTEGER,
                start_sec REAL NOT NULL,
                end_sec REAL NOT NULL,
                clip_type TEXT DEFAULT 'jogada_boa',
                virality_score INTEGER DEFAULT 0,
                hook TEXT,
                suggested_title TEXT,
                reason TEXT,
                preview_path TEXT,
                vertical_path TEXT,
                final_path TEXT,
                ass_path TEXT,
                status TEXT NOT NULL DEFAULT 'pending_review',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS token_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent TEXT NOT NULL,
                model TEXT NOT NULL,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                vod_id TEXT,
                clip_id INTEGER,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS agent_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent TEXT NOT NULL,
                model TEXT NOT NULL,
                status TEXT NOT NULL,
                latency_ms INTEGER DEFAULT 0,
                input_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                vod_id TEXT,
                clip_id INTEGER,
                error_message TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS clip_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                clip_id INTEGER NOT NULL,
                platform TEXT NOT NULL DEFAULT 'tiktok',
                views INTEGER NOT NULL DEFAULT 0,
                likes INTEGER NOT NULL DEFAULT 0,
                shares INTEGER NOT NULL DEFAULT 0,
                completion_pct REAL NOT NULL DEFAULT 0.0,
                created_at TEXT NOT NULL
            );
            """
        )
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(clips)").fetchall()}
        if "review_tags" not in cols:
            conn.execute("ALTER TABLE clips ADD COLUMN review_tags TEXT")
        if "review_note" not in cols:
            conn.execute("ALTER TABLE clips ADD COLUMN review_note TEXT")


def upsert_vod(
    db_path: Path,
    *,
    vod_id: str,
    source_path: str,
    title: str = "",
    game: str = "auto",
    duration_sec: float = 0.0,
    width: int = 1920,
    height: int = 1080,
    fps: float = 30.0,
) -> None:
    init_db(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO vods (vod_id, source_path, title, game, duration_sec, width, height, fps, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(vod_id) DO UPDATE SET
                source_path = excluded.source_path,
                title = COALESCE(NULLIF(excluded.title, ''), vods.title),
                game = COALESCE(NULLIF(excluded.game, 'auto'), vods.game),
                duration_sec = CASE WHEN excluded.duration_sec > 0 THEN excluded.duration_sec ELSE vods.duration_sec END,
                width = CASE WHEN excluded.width > 0 THEN excluded.width ELSE vods.width END,
                height = CASE WHEN excluded.height > 0 THEN excluded.height ELSE vods.height END,
                fps = CASE WHEN excluded.fps > 0 THEN excluded.fps ELSE vods.fps END
            """,
            (vod_id, source_path, title, game, duration_sec, width, height, fps, _now_iso()),
        )


def get_vod(db_path: Path, vod_id: str) -> dict[str, Any] | None:
    init_db(db_path)
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM vods WHERE vod_id = ?", (vod_id,)).fetchone()
        return dict(row) if row else None


def save_vod_layout(db_path: Path, vod_id: str, layout_dict: dict[str, Any]) -> None:
    init_db(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE vods SET layout_json = ? WHERE vod_id = ?",
            (json.dumps(layout_dict, ensure_ascii=False), vod_id),
        )


def get_vod_layout(db_path: Path, vod_id: str) -> dict[str, Any] | None:
    vod = get_vod(db_path, vod_id)
    if not vod or not vod.get("layout_json"):
        return None
    return json.loads(vod["layout_json"])


def save_vod_dead_time(db_path: Path, vod_id: str, keep_segments: list[tuple[float, float]]) -> None:
    init_db(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE vods SET dead_time_json = ? WHERE vod_id = ?",
            (json.dumps(keep_segments), vod_id),
        )


def get_vod_dead_time(db_path: Path, vod_id: str) -> list[tuple[float, float]] | None:
    vod = get_vod(db_path, vod_id)
    if not vod or not vod.get("dead_time_json"):
        return None
    raw = json.loads(vod["dead_time_json"])
    return [(float(s), float(e)) for s, e in raw]


def replace_matches(
    db_path: Path,
    vod_id: str,
    matches: list[dict[str, Any]],
) -> list[int]:
    init_db(db_path)
    ids: list[int] = []
    now = _now_iso()
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM matches WHERE vod_id = ?", (vod_id,))
        for m in matches:
            cur = conn.execute(
                """
                INSERT INTO matches (vod_id, match_index, game, start_sec, end_sec, label, confidence, exported_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    vod_id,
                    int(m["match_index"]),
                    str(m.get("game") or ""),
                    float(m["start_sec"]),
                    float(m["end_sec"]),
                    str(m.get("label") or ""),
                    float(m.get("confidence", 1.0)),
                    str(m.get("exported_path") or ""),
                    now,
                ),
            )
            ids.append(int(cur.lastrowid))
    return ids


def list_matches(db_path: Path, vod_id: str) -> list[dict[str, Any]]:
    init_db(db_path)
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM matches WHERE vod_id = ? ORDER BY match_index ASC",
            (vod_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def insert_clip(
    db_path: Path,
    *,
    vod_id: str,
    start_sec: float,
    end_sec: float,
    clip_type: str = "jogada_boa",
    virality_score: int = 0,
    hook: str = "",
    suggested_title: str = "",
    reason: str = "",
    match_id: int | None = None,
    preview_path: str = "",
    status: str = "pending_review",
) -> int:
    init_db(db_path)
    now = _now_iso()
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO clips (
                vod_id, match_id, start_sec, end_sec, clip_type, virality_score,
                hook, suggested_title, reason, preview_path, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                vod_id,
                match_id,
                float(start_sec),
                float(end_sec),
                clip_type,
                int(virality_score),
                hook,
                suggested_title,
                reason,
                preview_path,
                status,
                now,
                now,
            ),
        )
        return int(cur.lastrowid)


def get_clip(db_path: Path, clip_id: int) -> dict[str, Any] | None:
    init_db(db_path)
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        return dict(row) if row else None


def list_clips(
    db_path: Path,
    *,
    vod_id: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []
    if vod_id:
        clauses.append("vod_id = ?")
        params.append(vod_id)
    if status:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM clips {where} ORDER BY virality_score DESC, id ASC",
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def update_clip_status(
    db_path: Path,
    clip_id: int,
    status: str,
    *,
    vertical_path: str | None = None,
    final_path: str | None = None,
    ass_path: str | None = None,
    preview_path: str | None = None,
) -> None:
    init_db(db_path)
    sets = ["status = ?", "updated_at = ?"]
    params: list[Any] = [status, _now_iso()]
    if vertical_path is not None:
        sets.append("vertical_path = ?")
        params.append(vertical_path)
    if final_path is not None:
        sets.append("final_path = ?")
        params.append(final_path)
    if ass_path is not None:
        sets.append("ass_path = ?")
        params.append(ass_path)
    if preview_path is not None:
        sets.append("preview_path = ?")
        params.append(preview_path)
    params.append(clip_id)
    with _connect(db_path) as conn:
        conn.execute(f"UPDATE clips SET {', '.join(sets)} WHERE id = ?", tuple(params))


def approve_clips(db_path: Path, clip_ids: list[int]) -> int:
    if not clip_ids:
        return 0
    init_db(db_path)
    placeholders = ",".join("?" for _ in clip_ids)
    with _connect(db_path) as conn:
        cur = conn.execute(
            f"UPDATE clips SET status = 'approved', updated_at = ? WHERE id IN ({placeholders})",
            (_now_iso(), *clip_ids),
        )
        return int(cur.rowcount)


def reject_clips(
    db_path: Path,
    clip_ids: list[int],
    *,
    tags: list[str] | None = None,
    note: str = "",
) -> int:
    if not clip_ids:
        return 0
    init_db(db_path)
    placeholders = ",".join("?" for _ in clip_ids)
    tags_json = json.dumps([t.strip() for t in (tags or []) if t.strip()], ensure_ascii=False)
    with _connect(db_path) as conn:
        cur = conn.execute(
            f"UPDATE clips SET status = 'rejected', review_tags = ?, review_note = ?, updated_at = ? WHERE id IN ({placeholders})",
            (tags_json, note.strip(), _now_iso(), *clip_ids),
        )
        return int(cur.rowcount)


def log_clip_metrics(
    db_path: Path,
    *,
    clip_id: int,
    platform: str = "tiktok",
    views: int = 0,
    likes: int = 0,
    shares: int = 0,
    completion_pct: float = 0.0,
) -> int:
    init_db(db_path)
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO clip_metrics (clip_id, platform, views, likes, shares, completion_pct, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(clip_id),
                platform.strip() or "tiktok",
                int(views),
                int(likes),
                int(shares),
                float(completion_pct),
                _now_iso(),
            ),
        )
        return int(cur.lastrowid)


def list_clip_metrics(db_path: Path, clip_id: int | None = None) -> list[dict[str, Any]]:
    init_db(db_path)
    with _connect(db_path) as conn:
        if clip_id is not None:
            rows = conn.execute(
                "SELECT * FROM clip_metrics WHERE clip_id = ? ORDER BY id DESC",
                (int(clip_id),),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM clip_metrics ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


def log_token_usage(
    db_path: Path,
    *,
    agent: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    vod_id: str | None = None,
    clip_id: int | None = None,
) -> None:
    init_db(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO token_usage (agent, model, input_tokens, output_tokens, vod_id, clip_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (agent, model, int(input_tokens), int(output_tokens), vod_id, clip_id, _now_iso()),
        )


def log_agent_run(
    db_path: Path,
    *,
    agent: str,
    model: str,
    status: str,
    latency_ms: int = 0,
    input_tokens: int = 0,
    output_tokens: int = 0,
    vod_id: str | None = None,
    clip_id: int | None = None,
    error_message: str | None = None,
) -> None:
    init_db(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO agent_runs (
                agent, model, status, latency_ms, input_tokens, output_tokens,
                vod_id, clip_id, error_message, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                agent,
                model,
                status,
                int(latency_ms),
                int(input_tokens),
                int(output_tokens),
                vod_id,
                clip_id,
                error_message,
                _now_iso(),
            ),
        )


def get_token_stats(db_path: Path) -> list[dict[str, Any]]:
    init_db(db_path)
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                agent,
                model,
                COUNT(*) AS calls,
                SUM(input_tokens) AS total_in,
                SUM(output_tokens) AS total_out
            FROM token_usage
            GROUP BY agent, model
            ORDER BY (SUM(input_tokens) + SUM(output_tokens)) DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def get_agent_run_stats(db_path: Path) -> list[dict[str, Any]]:
    init_db(db_path)
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                agent,
                COUNT(*) AS runs,
                SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS ok_runs,
                ROUND(AVG(latency_ms), 0) AS avg_latency_ms
            FROM agent_runs
            GROUP BY agent
            ORDER BY runs DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]
