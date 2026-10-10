"""Durable local journal and worker lock for article generation.

A Notion create whose outcome is uncertain is never retried automatically.
"""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from pathlib import Path


class Journal:
    def __init__(self, directory: str | os.PathLike, *, dry_run: bool = False) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.dry_run = dry_run
        self.lock = (self.directory / "generate.lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            raise
        self.db = sqlite3.connect(self.directory / "journal.sqlite")
        os.chmod(self.directory / "journal.sqlite", 0o600)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS requests(fingerprint TEXT PRIMARY KEY, created_at TEXT, status TEXT, page_id TEXT, title TEXT);
            CREATE TABLE IF NOT EXISTS creates(request TEXT PRIMARY KEY, title TEXT, state TEXT, page_id TEXT, created_at TEXT);
        """)

    def close(self) -> None:
        self.db.close()
        self.lock.close()

    def recent(self, fingerprint: str, since_iso: str) -> dict | None:
        row = self.db.execute("SELECT created_at, status, page_id, title FROM requests WHERE fingerprint=? AND created_at>=? AND status='completed'",
                              (fingerprint, since_iso)).fetchone()
        return None if row is None else {"created_at": row[0], "status": row[1], "page_id": row[2], "title": row[3]}

    def pending(self) -> list[dict]:
        return [{"request": r[0], "title": r[1]} for r in self.db.execute("SELECT request, title FROM creates WHERE state='pending'")]

    def resolve_pending(self, request: str, page_id: str | None) -> None:
        with self.db:
            if page_id:
                self.db.execute("UPDATE creates SET state='created', page_id=? WHERE request=?", (page_id, request))
            else:
                self.db.execute("UPDATE creates SET state='absent' WHERE request=?", (request,))

    def reserve(self, request: str, title: str, created_at: str) -> None:
        if self.dry_run:
            return
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO creates VALUES(?,?,?,?,?)", (request, title, "pending", "", created_at))

    def created(self, request: str, page_id: str) -> None:
        if self.dry_run:
            return
        with self.db:
            self.db.execute("UPDATE creates SET state='created', page_id=? WHERE request=?", (page_id, request))

    def record(self, fingerprint: str, created_at: str, status: str, page_id: str = "", title: str = "") -> None:
        if self.dry_run:
            return
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO requests VALUES(?,?,?,?,?)", (fingerprint, created_at, status, page_id, title))

    def report(self, value: dict, name: str) -> str:
        target = self.directory / name
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False, default=str))
        os.chmod(tmp, 0o600)
        tmp.replace(target)
        return str(target)
