"""SQLite WAL storage, BEGIN IMMEDIATE transaction management, and atomic JSON persistence."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Iterator


class RevisionConflictError(RuntimeError):
    """Raised when an optimistic-lock revision update detects a stale expected revision."""

    def __init__(self, expected_revision: int, actual_revision: int) -> None:
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        super().__init__(
            f"Optimistic lock revision conflict: expected={expected_revision}, actual={actual_revision}"
        )


def resolve_project_root() -> Path:
    """Resolve the repository root directory from package location."""
    return Path(__file__).resolve().parents[3]


def load_json_config(relative_path: str) -> dict[str, Any]:
    """Load a JSON file relative to project root, returning an empty dict if missing."""
    candidate = resolve_project_root() / relative_path
    if not candidate.exists():
        return {}
    with candidate.open("r", encoding="utf-8") as fh:
        payload = json.load(fh)
    if not isinstance(payload, dict):
        return {}
    return payload


def compute_canonical_hash(payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hex digest of a canonical JSON payload."""
    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]


def atomic_write_json(target_path: str | Path, payload: dict[str, Any] | list[Any]) -> Path:
    """Atomically write JSON payload to disk using tempfile + os.replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, dest)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return dest


class TrailWalStore:
    """Lightweight SQLite WAL store supporting BEGIN IMMEDIATE optimistic transactions."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        env_path = os.environ.get("TRAIL_DB_PATH", "")
        resolved = db_path if db_path is not None else (env_path or str(resolve_project_root() / "var" / "trail_rank.db"))
        self.db_path = Path(resolved)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        """Open a configured SQLite connection with WAL journal mode and busy timeout."""
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def immediate_transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute statements inside an exclusive BEGIN IMMEDIATE SQLite WAL transaction."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.immediate_transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trail_policy_state (
                    slot_id INTEGER PRIMARY KEY CHECK (slot_id = 1),
                    policy_version TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    terrain_weights_json TEXT NOT NULL,
                    closures_json TEXT NOT NULL,
                    rule_priorities_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trail_policy_history (
                    revision INTEGER PRIMARY KEY,
                    policy_version TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    terrain_weights_json TEXT NOT NULL,
                    closures_json TEXT NOT NULL,
                    rule_priorities_json TEXT NOT NULL,
                    change_note TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS hike_decision_records (
                    decision_id TEXT PRIMARY KEY,
                    query_id TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    policy_version TEXT NOT NULL,
                    ood_rejected INTEGER NOT NULL,
                    selected_count INTEGER NOT NULL,
                    eliminated_count INTEGER NOT NULL,
                    selected_trails_json TEXT NOT NULL,
                    eliminated_trails_json TEXT NOT NULL,
                    quota_voucher_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def check_wal_mode(self) -> str:
        """Inspect active SQLite journal mode."""
        conn = self.connect()
        try:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]) if row else "unknown"
        finally:
            conn.close()
