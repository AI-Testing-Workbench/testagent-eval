from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional

from .util import ConsoleError, stamp


TABLES = {"projects", "configs", "jobs", "evaluations"}


class Store:
    def __init__(self, path: Path):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    def init(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, data TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS configs (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, data TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, status TEXT NOT NULL, planned_at TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS jobs_due ON jobs(status, planned_at)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS evaluations (id TEXT PRIMARY KEY, status TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS evaluations_status ON evaluations(status, created_at)")

    def put(self, table: str, value: dict[str, Any]) -> dict[str, Any]:
        if table not in TABLES:
            raise ValueError("unknown table")
        if not value.get("id"):
            raise ValueError("record id is required")
        created = str(value.get("created_at") or stamp())
        value = {**value, "created_at": created}
        data = json.dumps(value, ensure_ascii=False)
        with self.connect() as conn:
            if table == "jobs":
                conn.execute(
                    "INSERT OR REPLACE INTO jobs(id, status, planned_at, created_at, data) VALUES (?, ?, ?, ?, ?)",
                    (value["id"], value["status"], value["planned_at"], created, data),
                )
            elif table == "evaluations":
                conn.execute(
                    "INSERT OR REPLACE INTO evaluations(id, status, created_at, data) VALUES (?, ?, ?, ?)",
                    (value["id"], value["status"], created, data),
                )
            else:
                conn.execute(
                    f"INSERT OR REPLACE INTO {table}(id, created_at, data) VALUES (?, ?, ?)",
                    (value["id"], created, data),
                )
        return value

    def get(self, table: str, ident: str) -> Optional[dict[str, Any]]:
        if table not in TABLES:
            raise ValueError("unknown table")
        with self.connect() as conn:
            row = conn.execute(f"SELECT data FROM {table} WHERE id = ?", (ident,)).fetchone()
        return json.loads(row["data"]) if row else None

    def list(self, table: str) -> list[dict[str, Any]]:
        if table not in TABLES:
            raise ValueError("unknown table")
        order = "created_at DESC"
        if table == "jobs":
            order = "planned_at DESC"
        with self.connect() as conn:
            rows = conn.execute(f"SELECT data FROM {table} ORDER BY {order}").fetchall()
        return [json.loads(row["data"]) for row in rows]

    def delete(self, table: str, ident: str) -> bool:
        if table not in TABLES:
            raise ValueError("unknown table")
        with self.connect() as conn:
            return conn.execute(f"DELETE FROM {table} WHERE id = ?", (ident,)).rowcount > 0

    def patch(self, table: str, ident: str, value: dict[str, Any]) -> dict[str, Any]:
        if table not in TABLES:
            raise ValueError("unknown table")
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(f"SELECT data FROM {table} WHERE id = ?", (ident,)).fetchone()
            if not row:
                conn.execute("ROLLBACK")
                raise ConsoleError("Record not found", 404, "not_found")
            item = json.loads(row["data"])
            item.update(value)
            item["updated_at"] = stamp()
            data = json.dumps(item, ensure_ascii=False)
            if table == "jobs":
                conn.execute(
                    "UPDATE jobs SET status = ?, planned_at = ?, data = ? WHERE id = ?",
                    (item["status"], item["planned_at"], data, ident),
                )
            elif table == "evaluations":
                conn.execute("UPDATE evaluations SET status = ?, data = ? WHERE id = ?", (item["status"], data, ident))
            else:
                conn.execute(f"UPDATE {table} SET data = ? WHERE id = ?", (data, ident))
            conn.execute("COMMIT")
        return item

    def claim(self, moment: str) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, data FROM jobs WHERE status = 'scheduled' AND planned_at <= ? ORDER BY planned_at, created_at LIMIT 1",
                (moment,),
            ).fetchone()
            if not row:
                conn.execute("COMMIT")
                return None
            item = json.loads(row["data"])
            item["status"] = "running"
            item["started_at"] = stamp()
            item["updated_at"] = item["started_at"]
            conn.execute(
                "UPDATE jobs SET status = ?, data = ? WHERE id = ? AND status = 'scheduled'",
                ("running", json.dumps(item, ensure_ascii=False), row["id"]),
            )
            conn.execute("COMMIT")
        return item

    def claim_evaluation(self) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, data FROM evaluations WHERE status = 'preparing' ORDER BY created_at LIMIT 1"
            ).fetchone()
            if not row:
                conn.execute("COMMIT")
                return None
            item = json.loads(row["data"])
            item["status"] = "evaluating"
            item["started_at"] = stamp()
            item["updated_at"] = item["started_at"]
            conn.execute(
                "UPDATE evaluations SET status = ?, data = ? WHERE id = ? AND status = 'preparing'",
                ("evaluating", json.dumps(item, ensure_ascii=False), row["id"]),
            )
            conn.execute("COMMIT")
        return item

    def recover(self) -> None:
        for table, states in (("jobs", {"running", "stopping"}), ("evaluations", {"preparing", "evaluating", "stopping"})):
            for item in self.list(table):
                if item.get("status") not in states:
                    continue
                item["status"] = "interrupted"
                item["finished_at"] = stamp()
                item["error"] = "The service restarted while this operation was running."
                self.patch(table, item["id"], item)

    def add_jobs(self, values: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        return [self.put("jobs", item) for item in values]
