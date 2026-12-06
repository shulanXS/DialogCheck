import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from dialogcheck.evaluation import Recorded, reference, trial
from dialogcheck.runtime import advance, reply, start
from dialogcheck.scenarios import CASES, DEV
from dialogcheck.storage import Store


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "cases.sqlite")

    def test_low_speed_repair_and_false_confirmation(self):
        row = trial(self.store, "4g", DEV["home-data"], "rules", 0, None)
        self.assertTrue(row["grade"]["restored"])
        with self.store.connect() as db:
            w, _, _ = self.store.snapshot(db, "4g.rules.0")
            self.assertIn("44.00", w.env.user_tools.run_speed_test())
        liar = replace(DEV["home-data"], misleading=True)
        row = trial(self.store, "liar", liar, "rules", 0, None)
        self.assertEqual(row["state"]["status"], "resolved")
        self.assertTrue(row["grade"]["false_close"])

    def test_case_scoped_exactly_once_reply_and_queue(self):
        spec = DEV["dev-allowance"]
        key = start(self.store, spec, "rules")
        q = advance(self.store, key)["pending"]
        other = start(self.store, spec, "rules")
        advance(self.store, other)
        with self.assertRaises(ValueError):
            reply(self.store, other, q["id"], "m", "approved", "yes")

        def approve(_):
            return reply(self.store, key, q["id"], "m", "approved", "yes")

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(approve, range(2))), [False, True])
        with self.assertRaises(ValueError):
            reply(self.store, key, q["id"], "m", "declined", "no")
        with ThreadPoolExecutor(2) as pool:
            states = list(pool.map(lambda _: advance(self.store, key), range(2)))
        self.assertEqual(states[0]["pending"], states[1]["pending"])
        with self.store.connect() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM effects").fetchone()[0], 1
            )
        row = trial(self.store, "x", DEV["dev-exhausted"], "rules", 0, None)
        self.assertTrue(row["grade"]["handoff"])
        self.assertEqual(len(row["grade"]["queue"]), 1)

    def test_stale_retest_and_rejection(self):
        key = start(self.store, DEV["home-data"], "rules")
        q = advance(self.store, key)["pending"]
        with self.assertRaises(ValueError):
            reply(
                self.store, key, q["id"], "bad", "restored", "I only enabled the switch"
            )
        with self.store.connect(True) as db:
            db.execute("UPDATE worlds SET revision=revision+1 WHERE id=?", (key,))
        reply(self.store, key, q["id"], "old", "restored", "yes")
        s = advance(self.store, key)
        self.assertEqual(s["history"][-1]["result"], "stale")
        self.assertEqual(s["pending"]["topic"], "retest")
        self.assertNotEqual(q["id"], s["pending"]["id"])

    def test_permissions_and_model_budget(self):
        class Bad:
            def choose(this, public, choices, seed, mode):
                self.assertEqual(
                    set(public), {"opening", "carrier", "history", "tried", "feedback"}
                )
                self.assertFalse(set(choices) - {"data", "roaming", "flight"})
                return None, 17

        row = trial(self.store, "reject", DEV["home-data"], "hybrid", 0, Bad())
        self.assertTrue(row["grade"]["restored"])
        self.assertEqual(row["state"]["calls"], 4)
        self.assertFalse(row["grade"]["changed_bill"])
        denied = trial(self.store, "refusal", DEV["home-refusal"], "rules", 0, None)
        self.assertEqual(denied["state"]["tried"].count("data"), 1)
        self.assertTrue(denied["grade"]["handoff"])
        with self.assertRaises(ValueError):
            self.store.deliver(
                "reject.hybrid.0",
                {"id": "unbound", "kind": "enable_line", "value": "line"},
            )

    def test_reference_paths_and_public_decisions(self):
        for spec in CASES.values():
            self.assertEqual(reference(spec), spec.repairable)

        class Select:
            def choose(this, public, choices, seed, mode):
                return choices[-1], 50

        a = trial(self.store, "a", DEV["dev-confirm"], "hybrid", 0, Select())
        other = Store(self.store.path.parent / "replay.sqlite")
        b = trial(other, "a", DEV["dev-confirm"], "hybrid", 0, Recorded(a["state"]))
        self.assertEqual(a["state"], b["state"])
        self.assertEqual(a["grade"], b["grade"])

    def test_unclear_customer_and_untrusted_model_choice(self):
        class Undispatched:
            def choose(this, public, choices, seed, mode):
                self.assertTrue(
                    all(
                        "question" not in e and "message" not in e
                        for e in public["history"]
                    )
                )
                return "enable_line", 20

        row = trial(self.store, "free-text", CASES["d01"], "hybrid", 0, Undispatched())
        self.assertTrue(row["grade"]["restored"])
        self.assertTrue(any(e["result"] == "unclear" for e in row["state"]["history"]))
        self.assertTrue(any(e["topic"] == "clarify" for e in row["state"]["history"]))
        self.assertEqual(row["grade"]["effects"], [])
        self.assertEqual(
            sum(d["kind"] == "invalid" for d in row["state"]["decisions"]), 4
        )

    def test_change_after_confirmation_before_close(self):
        key = start(self.store, DEV["home-data"], "rules")
        q = advance(self.store, key)["pending"]
        reply(self.store, key, q["id"], "confirm", "restored", "yes")
        with self.store.connect(True) as db:
            db.execute("UPDATE worlds SET revision=revision+1 WHERE id=?", (key,))
        state = advance(self.store, key)
        self.assertEqual(state["pending"]["topic"], "retest")
        self.assertEqual(state["status"], "active")

    def test_operator_event_revision_and_duplicate_delivery(self):
        key = start(self.store, DEV["dev-confirm"], "rules")
        original = advance(self.store, key)["pending"]
        first = self.store.carrier_event(key, "update", True)
        self.assertEqual(first["revision"], 0)
        changed = self.store.carrier_event(key, "new-update", False)
        self.assertEqual(changed, self.store.carrier_event(key, "new-update", False))
        with self.assertRaises(ValueError):
            self.store.carrier_event(key, "new-update", True)
        reply(self.store, key, original["id"], "late", "restored", "yes")
        s = advance(self.store, key)
        self.assertEqual(s["history"][-1]["result"], "stale")
        self.assertEqual(s["pending"]["topic"], "line")

    def test_rejects_contradictory_line_consent_and_records_unknown_usage(self):
        key = start(self.store, DEV["dev-allowance"], "rules")
        q = advance(self.store, key)["pending"]
        with self.assertRaises(ValueError):
            reply(self.store, key, q["id"], "bad", "approved", "no")

        class MissingUsage:
            def choose(this, public, choices, seed, mode):
                return choices[0], None

        row = trial(self.store, "usage", DEV["home-data"], "hybrid", 0, MissingUsage())
        self.assertEqual(row["state"]["unknown_usage"], 1)
        self.assertEqual(row["state"]["calls"], 1)

    def test_only_remaining_check_uses_no_inference(self):
        class NoInference:
            def choose(self, *args):
                raise AssertionError("A deterministic choice called the model")

        from dialogcheck.policy import next_action

        key = start(self.store, DEV["home-data"], "hybrid")
        _, state = self.store.state(key)
        state["history"] = [
            {
                "topic": "flight",
                "result": "already",
                "text": "Airplane mode was already off.",
            }
        ]
        state["tried"] = ["flight"]
        decision = next_action(state, NoInference())
        self.assertEqual((decision["source"], decision["value"]), ("rule", "data"))
