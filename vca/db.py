"""Estado persistente en SQLite: propuestas, palabras clave, aprendizaje y trabajos."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Esquema de la 0.2.0. No se toca: lo que cambia después va en MIGRATIONS.
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS gsc_rows (
    snapshot TEXT NOT NULL,
    query TEXT NOT NULL,
    page TEXT NOT NULL,
    clicks INTEGER NOT NULL,
    impressions INTEGER NOT NULL,
    position REAL,
    PRIMARY KEY (snapshot, query, page)
);
CREATE TABLE IF NOT EXISTS keywords (
    keyword TEXT PRIMARY KEY,
    snapshot TEXT NOT NULL,
    impressions INTEGER NOT NULL DEFAULT 0,
    clicks INTEGER NOT NULL DEFAULT 0,
    position REAL,
    page TEXT,
    suggest_hits INTEGER NOT NULL DEFAULT 0,
    suggest_rank INTEGER,
    intent TEXT,
    covered_by TEXT,
    service TEXT,
    features TEXT,
    score REAL
);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    kind TEXT NOT NULL,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT,
    target_keyword TEXT,
    keywords TEXT,
    intent TEXT,
    angle TEXT,
    outline TEXT,
    rationale TEXT,
    service TEXT,
    features TEXT,
    predicted REAL,
    status TEXT NOT NULL,
    feedback TEXT,
    rejection TEXT,
    draft TEXT,
    branch TEXT,
    pr_number INTEGER,
    pr_url TEXT,
    head_sha TEXT,
    publishing_since TEXT,
    merged_at TEXT,
    live_at TEXT,
    indexed_at TEXT,
    index_alerted INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    last_action TEXT
);
CREATE TABLE IF NOT EXISTS outcomes (
    proposal_id INTEGER NOT NULL,
    day INTEGER NOT NULL,
    measured TEXT NOT NULL,
    impressions INTEGER,
    clicks INTEGER,
    position REAL,
    baseline_impressions INTEGER,
    score REAL,
    PRIMARY KEY (proposal_id, day)
);
CREATE TABLE IF NOT EXISTS weights (
    name TEXT PRIMARY KEY,
    value REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS prefs (
    dim TEXT NOT NULL,
    value TEXT NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0,
    rejected INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (dim, value)
);
CREATE TABLE IF NOT EXISTS insights (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created TEXT NOT NULL,
    memo TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    task TEXT NOT NULL,
    ok INTEGER NOT NULL,
    duration_ms INTEGER,
    cost_usd REAL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    name TEXT PRIMARY KEY,
    last_run TEXT,
    ok INTEGER,
    error TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT
);
"""

# Cambios de esquema en orden. PRAGMA user_version guarda cuántos lleva aplicados cada base de datos.
MIGRATIONS: Tuple[Tuple[str, ...], ...] = (
    (  # 1 · 0.3.0
        "ALTER TABLE proposals ADD COLUMN page TEXT",
        "ALTER TABLE proposals ADD COLUMN probe TEXT",
        "ALTER TABLE proposals ADD COLUMN notes TEXT",
        "ALTER TABLE proposals ADD COLUMN reminded_at TEXT",
        "ALTER TABLE proposals ADD COLUMN rebuilds INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE proposals ADD COLUMN commits TEXT",
        "ALTER TABLE proposals ADD COLUMN manual INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE proposals ADD COLUMN source TEXT",
        "ALTER TABLE proposals ADD COLUMN frame TEXT",
        """CREATE TABLE tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action TEXT NOT NULL,
            args TEXT NOT NULL,
            label TEXT NOT NULL,
            not_before REAL NOT NULL,
            started REAL,
            attempts INTEGER NOT NULL DEFAULT 0
        )""",
        """CREATE TABLE outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TEXT NOT NULL,
            text TEXT NOT NULL,
            buttons TEXT,
            filename TEXT,
            content BLOB
        )""",
        """CREATE TABLE index_status (
            page TEXT PRIMARY KEY,
            checked TEXT NOT NULL,
            verdict TEXT NOT NULL,
            coverage TEXT,
            last_crawl TEXT
        )""",
    ),
)

JSON_FIELDS = {"keywords", "outline", "features", "feedback", "draft", "probe", "notes", "commits"}

# Estados de una propuesta, en orden de vida.
STATUSES = (
    "proposed",    # en el plan, esperando decisión
    "approved",    # aprobada, en cola para redactar
    "drafting",    # redactando
    "review",      # borrador y PR listos, esperando decisión
    "publishing",  # aprobado el borrador: se pone la rama al día, se espera a CI y se fusiona
    "merged",      # fusionado en main, esperando al despliegue
    "live",        # visible en producción, en medición
    "measured",    # medición final hecha
    "rejected",    # descartada en el plan
    "discarded",   # borrador descartado
    "expired",     # nadie la decidió en una semana
    "failed",      # error; se puede reintentar
)
OPEN_STATUSES = ("proposed", "approved", "drafting", "review", "publishing", "failed")

# Cuánto se guarda de lo que crece solo.
KEEP_SNAPSHOTS = 12
KEEP_EVENT_DAYS = 180
KEEP_LLM_DAYS = 400


class DB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._local = threading.local()

    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        """Cierra la conexión de este hilo."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    @property
    def backup_dir(self) -> Path:
        return self.path.parent / "backups"

    def init(self) -> None:
        """Crea las tablas que falten y aplica las migraciones pendientes, con copia previa si ya había datos."""
        conn = self.conn()
        existing = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'proposals'").fetchone()
        conn.executescript(SCHEMA)
        conn.commit()
        if self.version() >= len(MIGRATIONS):
            return
        if existing:
            self.backup(self.backup_dir / f"antes-de-migrar-v{self.version()}.sqlite3")
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Otro proceso (el servicio, la línea de órdenes) puede haber migrado mientras se esperaba el bloqueo.
            for number, statements in enumerate(MIGRATIONS[self.version():], start=self.version() + 1):
                for sql in statements:
                    conn.execute(sql)
                conn.execute(f"PRAGMA user_version = {number}")
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def version(self) -> int:
        return int(self.conn().execute("PRAGMA user_version").fetchone()[0])

    def backup(self, path: Path) -> Path:
        """Copia consistente aunque el servicio esté escribiendo (API de copia de SQLite)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".tmp")
        target = sqlite3.connect(str(partial))
        try:
            self.conn().backup(target)
        finally:
            target.close()
        os.chmod(partial, 0o600)
        os.replace(partial, path)
        return path

    def rotate_backups(self, keep: int) -> None:
        """Deja solo las últimas copias diarias; las de antes de migrar no se tocan."""
        for old in sorted(self.backup_dir.glob("vca-*.sqlite3"))[:-keep]:
            old.unlink()

    def prune(self, today: datetime) -> None:
        """Borra lo que crece sin parar y ya no se consulta."""
        self.execute(
            "DELETE FROM gsc_rows WHERE snapshot NOT IN "
            "(SELECT DISTINCT snapshot FROM gsc_rows ORDER BY snapshot DESC LIMIT ?)", (KEEP_SNAPSHOTS,))
        for table, days in (("events", KEEP_EVENT_DAYS), ("llm_calls", KEEP_LLM_DAYS)):
            limit = (today.date() - timedelta(days=days)).isoformat()
            self.execute(f"DELETE FROM {table} WHERE substr(at, 1, 10) < ?", (limit,))

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        conn = self.conn()
        cur = conn.execute(sql, params)
        conn.commit()
        return cur

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        conn = self.conn()
        conn.executemany(sql, rows)
        conn.commit()

    def query(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        return [dict(r) for r in self.conn().execute(sql, params).fetchall()]

    def one(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        row = self.conn().execute(sql, params).fetchone()
        return dict(row) if row else None

    # --- meta ---------------------------------------------------------------

    def get_meta(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM meta WHERE key = ?", (key,))
        return json.loads(row["value"]) if row else default

    def set_meta(self, key: str, value: Any) -> None:
        if value is None:
            self.execute("DELETE FROM meta WHERE key = ?", (key,))
            return
        self.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    # --- eventos ------------------------------------------------------------

    def log_event(self, at: datetime, kind: str, detail: Any = None) -> None:
        text = detail if isinstance(detail, str) or detail is None else json.dumps(detail, ensure_ascii=False)
        self.execute("INSERT INTO events (at, kind, detail) VALUES (?, ?, ?)", (at.isoformat(), kind, text))

    # --- propuestas ---------------------------------------------------------

    @staticmethod
    def _encode(fields: Dict[str, Any]) -> Dict[str, Any]:
        return {
            k: json.dumps(v, ensure_ascii=False) if k in JSON_FIELDS and v is not None else v
            for k, v in fields.items()
        }

    @staticmethod
    def _decode(row: Dict[str, Any]) -> Dict[str, Any]:
        for key in JSON_FIELDS:
            if row.get(key):
                row[key] = json.loads(row[key])
        return row

    def add_proposal(self, at: datetime, fields: Dict[str, Any]) -> int:
        data = self._encode({**fields, "created": at.isoformat(), "updated": at.isoformat()})
        data.setdefault("status", "proposed")
        cols = ", ".join(data)
        marks = ", ".join("?" for _ in data)
        cur = self.execute(f"INSERT INTO proposals ({cols}) VALUES ({marks})", list(data.values()))
        return int(cur.lastrowid or 0)

    def update_proposal(self, pid: int, at: datetime, only_in: str = "", **fields: Any) -> bool:
        """Con `only_in`, solo si está en ese estado. Devuelve si la ha cambiado."""
        data = self._encode({**fields, "updated": at.isoformat()})
        sets = ", ".join(f"{k} = ?" for k in data)
        where, params = ("id = ? AND status = ?", [pid, only_in]) if only_in else ("id = ?", [pid])
        return self.execute(f"UPDATE proposals SET {sets} WHERE {where}", [*data.values(), *params]).rowcount > 0

    def mark_reminded(self, pid: int, at: datetime) -> None:
        """Sin tocar `updated`, que dice desde cuándo está la propuesta como está."""
        self.execute("UPDATE proposals SET reminded_at = ? WHERE id = ?", (at.isoformat(), pid))

    def proposal(self, pid: int) -> Optional[Dict[str, Any]]:
        row = self.one("SELECT * FROM proposals WHERE id = ?", (pid,))
        return self._decode(row) if row else None

    def proposals(self, statuses: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
        if statuses:
            marks = ", ".join("?" for _ in statuses)
            rows = self.query(f"SELECT * FROM proposals WHERE status IN ({marks}) ORDER BY id", list(statuses))
        else:
            rows = self.query("SELECT * FROM proposals ORDER BY id")
        return [self._decode(r) for r in rows]

    def knows_commit(self, sha: str) -> bool:
        """Si el commit es del agente o ya lo ha tenido en cuenta en alguna propuesta."""
        return self.one("SELECT 1 FROM proposals WHERE head_sha = ? OR commits LIKE ? LIMIT 1", (sha, f'%"{sha}"%')) is not None

    def recent_decisions(self, limit: int = 20) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT id, kind, slug, title, category, intent, target_keyword, status, rejection, feedback "
            "FROM proposals WHERE status NOT IN ('proposed', 'expired') ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [self._decode(r) for r in rows]

    def status_counts(self) -> Dict[str, int]:
        rows = self.query("SELECT status, COUNT(*) AS n FROM proposals GROUP BY status")
        return {r["status"]: r["n"] for r in rows}

    # --- Search Console y palabras clave ------------------------------------

    def save_gsc_snapshot(self, snapshot: str, rows: Iterable[Dict[str, Any]]) -> None:
        self.execute("DELETE FROM gsc_rows WHERE snapshot = ?", (snapshot,))
        self.executemany(
            "INSERT OR REPLACE INTO gsc_rows (snapshot, query, page, clicks, impressions, position) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (snapshot, r["query"], r["page"], int(r["clicks"]), int(r["impressions"]), r.get("position"))
                for r in rows
            ],
        )

    def latest_gsc_snapshot(self) -> List[Dict[str, Any]]:
        row = self.one("SELECT MAX(snapshot) AS s FROM gsc_rows")
        if not row or not row["s"]:
            return []
        return self.query("SELECT * FROM gsc_rows WHERE snapshot = ?", (row["s"],))

    def save_keywords(self, snapshot: str, rows: Iterable[Dict[str, Any]]) -> None:
        self.execute("DELETE FROM keywords")
        self.executemany(
            "INSERT OR REPLACE INTO keywords (keyword, snapshot, impressions, clicks, position, page, suggest_hits, "
            "suggest_rank, intent, covered_by, service, features, score) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    r["keyword"], snapshot, r["impressions"], r["clicks"], r["position"], r["page"],
                    r["suggest_hits"], r["suggest_rank"], r["intent"], r["covered_by"], r["service"],
                    json.dumps(r["features"]), r["score"],
                )
                for r in rows
            ],
        )

    def keyword(self, keyword: str) -> Optional[Dict[str, Any]]:
        row = self.one("SELECT * FROM keywords WHERE keyword = ?", (keyword,))
        if row and row.get("features"):
            row["features"] = json.loads(row["features"])
        return row

    # --- aprendizaje --------------------------------------------------------

    def weights(self) -> Dict[str, float]:
        return {r["name"]: r["value"] for r in self.query("SELECT name, value FROM weights")}

    def set_weights(self, weights: Dict[str, float]) -> None:
        self.executemany(
            "INSERT INTO weights (name, value) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
            list(weights.items()),
        )

    def bump_pref(self, dim: str, value: str, approved: bool) -> None:
        if not value:
            return
        column = "approved" if approved else "rejected"
        self.execute(
            f"INSERT INTO prefs (dim, value, {column}) VALUES (?, ?, 1) "
            f"ON CONFLICT(dim, value) DO UPDATE SET {column} = {column} + 1",
            (dim, value),
        )

    def prefs(self) -> Dict[Tuple[str, str], Tuple[int, int]]:
        return {
            (r["dim"], r["value"]): (r["approved"], r["rejected"])
            for r in self.query("SELECT dim, value, approved, rejected FROM prefs")
        }

    def add_outcome(self, pid: int, day: int, at: datetime, impressions: int, clicks: int,
                    position: Optional[float], baseline: Optional[int], score: float) -> None:
        self.execute(
            "INSERT OR REPLACE INTO outcomes (proposal_id, day, measured, impressions, clicks, position, "
            "baseline_impressions, score) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (pid, day, at.isoformat(), impressions, clicks, position, baseline, score),
        )

    def has_outcome(self, pid: int, day: int) -> bool:
        return self.one("SELECT 1 FROM outcomes WHERE proposal_id = ? AND day = ?", (pid, day)) is not None

    def outcomes(self) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT o.*, p.kind, p.slug, p.title, p.category, p.intent, p.predicted, p.target_keyword "
            "FROM outcomes o JOIN proposals p ON p.id = o.proposal_id ORDER BY o.proposal_id, o.day"
        )

    def add_insight(self, at: datetime, memo: List[str]) -> None:
        self.execute("INSERT INTO insights (created, memo) VALUES (?, ?)", (at.isoformat(), json.dumps(memo, ensure_ascii=False)))

    def latest_insight(self) -> List[str]:
        row = self.one("SELECT memo FROM insights ORDER BY id DESC LIMIT 1")
        return json.loads(row["memo"]) if row else []

    # --- indexación en Google -----------------------------------------------

    def save_index(self, page: str, at: datetime, verdict: str, coverage: str, last_crawl: str) -> None:
        self.execute(
            "INSERT OR REPLACE INTO index_status (page, checked, verdict, coverage, last_crawl) VALUES (?, ?, ?, ?, ?)",
            (page, at.isoformat(), verdict, coverage, last_crawl),
        )

    def index_status(self) -> Dict[str, Dict[str, Any]]:
        return {r["page"]: r for r in self.query("SELECT * FROM index_status")}

    # --- avisos pendientes de enviar ------------------------------------------

    def outbox_add(self, at: datetime, text: str, buttons: Any = None,
                   filename: Optional[str] = None, content: Optional[bytes] = None) -> None:
        self.execute(
            "INSERT INTO outbox (at, text, buttons, filename, content) VALUES (?, ?, ?, ?, ?)",
            (at.isoformat(), text, json.dumps(buttons, ensure_ascii=False) if buttons else None, filename, content),
        )

    def outbox(self) -> List[Dict[str, Any]]:
        rows = self.query("SELECT * FROM outbox ORDER BY id")
        for row in rows:
            row["buttons"] = json.loads(row["buttons"]) if row["buttons"] else None
        return rows

    def outbox_remove(self, message_id: int) -> None:
        self.execute("DELETE FROM outbox WHERE id = ?", (message_id,))

    # --- uso de la IA -------------------------------------------------------

    def log_llm(self, at: datetime, task: str, ok: bool, duration_ms: int,
                cost_usd: Optional[float], error: Optional[str]) -> None:
        self.execute(
            "INSERT INTO llm_calls (at, task, ok, duration_ms, cost_usd, error) VALUES (?, ?, ?, ?, ?, ?)",
            (at.isoformat(), task, int(ok), duration_ms, cost_usd, error),
        )

    def llm_calls_on(self, day_iso: str) -> int:
        row = self.one("SELECT COUNT(*) AS n FROM llm_calls WHERE substr(at, 1, 10) = ?", (day_iso,))
        return int(row["n"]) if row else 0

    def llm_usage(self, since_iso: str) -> Dict[str, Any]:
        """Llamadas y coste equivalente en la API desde un día (con la suscripción no se paga aparte)."""
        row = self.one("SELECT COUNT(*) AS calls, SUM(cost_usd) AS cost FROM llm_calls WHERE substr(at, 1, 10) >= ?",
                       (since_iso,)) or {}
        return {"calls": int(row.get("calls") or 0), "cost": float(row.get("cost") or 0.0)}

    # --- trabajos programados ----------------------------------------------

    def job(self, name: str) -> Optional[Dict[str, Any]]:
        return self.one("SELECT * FROM jobs WHERE name = ?", (name,))

    def set_job(self, name: str, last_run: datetime, ok: Optional[bool] = None, error: Optional[str] = None) -> None:
        self.execute(
            "INSERT INTO jobs (name, last_run, ok, error) VALUES (?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET "
            "last_run = excluded.last_run, ok = excluded.ok, error = excluded.error",
            (name, last_run.isoformat(), None if ok is None else int(ok), error),
        )
