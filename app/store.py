"""Everything that must survive a restart: sessions and work orders, in one SQLite file."""
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from app.data import IST

DB_PATH = os.getenv("DB_PATH", "ops.db")
KEEP_TURNS = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    state      TEXT NOT NULL              -- JSON: turns, facts, evidence
);
CREATE TABLE IF NOT EXISTS work_orders (
    number         INTEGER PRIMARY KEY AUTOINCREMENT,
    building_id    TEXT NOT NULL,
    sop_id         TEXT NOT NULL,
    incident_start TEXT NOT NULL,
    priority       TEXT NOT NULL,
    team           TEXT NOT NULL,
    summary        TEXT NOT NULL,
    session_id     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    UNIQUE (building_id, sop_id, incident_start)   -- one order per incident
);
"""


class Store:
    def __init__(self, path=DB_PATH):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.executescript(SCHEMA)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    # ---------- sessions ----------

    def load_session(self, session_id):
        with closing(self._connect()) as db:
            row = db.execute("SELECT state FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        return json.loads(row["state"]) if row else {"turns": [], "facts": {}, "evidence": []}

    def save_session(self, session_id, state):
        state = {**state, "turns": state["turns"][-KEEP_TURNS:]}
        with closing(self._connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?)", (session_id, json.dumps(state)))

    # ---------- work orders ----------

    def create_work_order(self, breach, session_id):
        """Returns (order, created). The UNIQUE key makes a repeat return the existing order."""
        key = (breach.building["building_id"], breach.sop_id, breach.start.isoformat())
        with closing(self._connect()) as db, db:
            cursor = db.execute(
                "INSERT INTO work_orders (building_id, sop_id, incident_start, priority, team, summary,"
                " session_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (building_id, sop_id, incident_start) DO NOTHING",
                (*key, breach.priority, breach.team, breach.summary, session_id,
                 datetime.now(IST).isoformat(timespec="seconds")),
            )
            row = db.execute(
                "SELECT * FROM work_orders WHERE building_id = ? AND sop_id = ? AND incident_start = ?", key
            ).fetchone()
        return self._order(row), cursor.rowcount == 1

    def list_work_orders(self):
        with closing(self._connect()) as db:
            return [self._order(r) for r in db.execute("SELECT * FROM work_orders ORDER BY number")]

    @staticmethod
    def _order(row):
        order = dict(row)
        order["id"] = f"WO-{order.pop('number'):04d}"
        order.pop("incident_start")
        return order
