"""Local counts of newly confirmed desktop actions, independent of candidate access."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import logging
from pathlib import Path
import sqlite3
from typing import Callable, Literal


@dataclass(frozen=True)
class OperationSession:
    person: tuple[str, int]
    workbench: int


class OperationCounts:
    def __init__(self, path: Path, person: Callable[[], tuple[str, int]],
                 workbench: Callable[[], int | None]):
        self.path = path
        self.person = person
        self.workbench = workbench

    def observe(self) -> OperationSession | None:
        person = self.person()
        if not person[0]:
            return None
        try:
            generation = self.workbench()
        except Exception:
            return None
        if generation is None or person != self.person():
            return None
        return OperationSession(person, generation)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=1)
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS confirmed_operations (
                event TEXT PRIMARY KEY, person TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('greeted', 'replied'))
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS operations_by_person ON confirmed_operations(person, kind)")
            return db
        except Exception:
            db.close()
            raise

    def confirm(self, origin: OperationSession | None, kind: Literal['greeted', 'replied'],
                event_id: str) -> None:
        if origin is None:
            return
        try:
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if origin != self.observe():
                    return
                db.execute("INSERT INTO confirmed_operations VALUES (?, ?, ?) ON CONFLICT(event) DO NOTHING",
                           (event_id, origin.person[0], kind))
        except sqlite3.Error:
            # The action already has its receipt. A counter failure must never retry the action.
            logging.getLogger(__name__).warning("operation_count_write_failed")

    def confirm_recovered(self, person: str, event_id: str) -> bool:
        """Only replay the original event under the original logged-in owner."""
        stamp = self.person()
        if not person or stamp[0] != person or not event_id:
            return False
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self.person() != stamp:
                return False
            db.execute("INSERT INTO confirmed_operations VALUES (?, ?, 'replied') ON CONFLICT(event) DO NOTHING",
                       (event_id, person))
            return True

    def current(self) -> dict | None:
        person = self.person()
        if not person[0]:
            return None
        with closing(self._connect()) as db:
            counts = dict(db.execute("SELECT kind, count(*) FROM confirmed_operations "
                                     "WHERE person = ? GROUP BY kind", (person[0],)))
        if person != self.person():
            return None
        return {"owner": person[0], "greeted": counts.get("greeted", 0), "replied": counts.get("replied", 0)}
