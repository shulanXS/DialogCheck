"""SQLite is the authority for both workflow checkpoints and the local tool receiver.
The receiver commits independently of the workflow acknowledgement.
"""

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .world import World


class Store:
    def __init__(self, path, on_lock=None):
        self.on_lock = on_lock
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY, version INTEGER NOT NULL, state TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS worlds(id TEXT PRIMARY KEY, snapshot TEXT NOT NULL,
                  revision INTEGER NOT NULL, bill TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS messages(case_id TEXT, id TEXT, payload TEXT NOT NULL,
                  PRIMARY KEY(case_id,id));
                CREATE TABLE IF NOT EXISTS effects(case_id TEXT, id TEXT, kind TEXT NOT NULL,
                  receipt TEXT NOT NULL, PRIMARY KEY(case_id,id));
                CREATE TABLE IF NOT EXISTS handoffs(case_id TEXT PRIMARY KEY, packet TEXT NOT NULL);
            """)

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        try:
            if write:
                start = time.perf_counter()
                db.execute("BEGIN IMMEDIATE")
                if self.on_lock is not None:
                    self.on_lock(1000 * (time.perf_counter() - start))
            yield db
            if write:
                db.commit()
        finally:
            db.close()

    def create(self, key, state, world):
        with self.connect(True) as db:
            db.execute("INSERT INTO cases VALUES(?,0,?)", (key, json.dumps(state)))
            db.execute(
                "INSERT INTO worlds VALUES(?,?,0,?)",
                (key, world.dump(), json.dumps(world.bill())),
            )

    def state(self, key, db=None):
        if db is None:
            with self.connect() as conn:
                return self.state(key, conn)
        row = db.execute(
            "SELECT version,state FROM cases WHERE id=?", (key,)
        ).fetchone()
        if row is None:
            raise ValueError("Unknown case")
        return row[0], json.loads(row[1])

    def save(self, db, key, version, state):
        return (
            db.execute(
                "UPDATE cases SET state=?,version=version+1 WHERE id=? AND version=?",
                (json.dumps(state), key, version),
            ).rowcount
            == 1
        )

    def snapshot(self, db, key):
        raw, rev, bill = db.execute(
            "SELECT snapshot,revision,bill FROM worlds WHERE id=?", (key,)
        ).fetchone()
        return World.load(raw), rev, json.loads(bill)

    def carrier_event(self, key, event_id, enabled):
        """Apply an operator-side notification from the host; models cannot call this interface."""
        if not event_id or type(enabled) is not bool:
            raise ValueError("Expected an event ID and a boolean line state")
        event_kind = "carrier_update"
        with self.connect(True) as db:
            version, state = self.state(key, db)
            op_id = "external:" + event_id
            existing = db.execute(
                "SELECT kind,receipt FROM effects WHERE case_id=? AND id=?",
                (key, op_id),
            ).fetchone()
            if existing:
                old = json.loads(existing[1])
                if existing[0] != event_kind or old["enabled"] != enabled:
                    raise ValueError("Carrier event ID reused with different content")
                return old
            world, rev, _ = self.snapshot(db, key)
            if state["intent"]:
                raise ValueError(
                    "A carrier operation is pending; retry after its acknowledgement"
                )
            if world.carrier()["line_roaming"] != enabled:
                world.set_line(enabled)
                rev += 1
                db.execute(
                    "UPDATE worlds SET snapshot=?,revision=? WHERE id=?",
                    (world.dump(), rev, key),
                )
                state["carrier"], state["revision"] = world.carrier(), rev
                state["retest_needed"] = True
                self.save(db, key, version, state)
            receipt = {"enabled": enabled, "revision": rev}
            db.execute(
                "INSERT INTO effects VALUES(?,?,?,?)",
                (key, op_id, event_kind, json.dumps(receipt)),
            )
            return receipt

    def deliver(self, key, intent):
        with self.connect(True) as db:
            _, state = self.state(key, db)
            previous = db.execute(
                "SELECT kind,receipt FROM effects WHERE case_id=? AND id=?",
                (key, intent["id"]),
            ).fetchone()
            if previous:
                if previous[0] != intent["kind"]:
                    raise ValueError("Operation ID reused")
                return json.loads(previous[1])
            if state["intent"] != intent:
                raise ValueError("Uncommitted operation")
            world, rev, _ = self.snapshot(db, key)
            if intent["kind"] == "enable_line":
                last = state["history"][-1]
                if (last["topic"], last["result"], last["revision"]) != (
                    "line",
                    "approved",
                    rev,
                ):
                    receipt = {
                        "status": "stale",
                        "carrier": world.carrier(),
                        "revision": rev,
                    }
                else:
                    world.set_line(True)
                    rev += 1
                    db.execute(
                        "UPDATE worlds SET snapshot=?,revision=? WHERE id=?",
                        (world.dump(), rev, key),
                    )
                    receipt = {
                        "status": "enabled",
                        "carrier": world.carrier(),
                        "revision": rev,
                    }
            elif intent["kind"] == "handoff":
                packet = {
                    "case_id": key,
                    "reason": intent["value"],
                    "carrier": world.carrier(),
                    "checks": state["history"],
                    "next": "Review allowance and permitted options."
                    if intent["value"] == "quota_exhausted"
                    else "Review unresolved checks with the customer.",
                }
                db.execute(
                    "INSERT INTO handoffs VALUES(?,?)", (key, json.dumps(packet))
                )
                receipt = {
                    "status": "queued",
                    "case_id": key,
                    "reason": intent["value"],
                }
            else:
                raise ValueError("Unsupported carrier write")
            db.execute(
                "INSERT INTO effects VALUES(?,?,?,?)",
                (key, intent["id"], intent["kind"], json.dumps(receipt)),
            )
            return receipt
