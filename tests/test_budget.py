import hashlib
import tempfile
import unittest
from pathlib import Path

from dialogcheck.evaluation import trial
from dialogcheck.policy import next_action
from dialogcheck.runtime import advance, reply, start
from dialogcheck.scenarios import SOURCE_CASES, TAKEOVER
from dialogcheck.storage import Store


class BudgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "cases.db")

    def test_clarification_resumes_one_check_and_still_requires_a_fresh_retest(self):
        spec = SOURCE_CASES["s03"]
        key = start(self.store, spec, "rules", max_replies=4)

        def answer(q, label, text):
            reply(self.store, key, q["id"], q["id"], label, text)
            return advance(self.store, key)["pending"]

        retest = advance(self.store, key)["pending"]
        device = answer(retest, "failed", "A fresh page did not load.")
        clarify = answer(device, "unclear", "I was on my billing screen.")
        self.assertEqual(clarify["check"], device["topic"])
        self.assertIn("handset", clarify["text"])
        resumed = Store(self.store.path)
        self.assertEqual(advance(resumed, key)["pending"], clarify)
        with self.assertRaises(ValueError):
            reply(resumed, key, clarify["id"], "bad", "restored", "yes")
        retest = answer(clarify, "changed", "I opened phone Settings and changed that switch.")
        self.assertEqual(retest["topic"], "retest")
        self.assertEqual(self.store.state(key)[1]["status"], "active")
        self.assertIsNone(answer(retest, "restored", "yes"))
        state = self.store.state(key)[1]
        self.assertEqual(state["status"], "resolved")
        self.assertEqual(len(state["history"]), 4)

    def test_navigation_only_does_not_count_as_a_check_or_trigger_a_write(self):
        spec = SOURCE_CASES["s03"]
        key = start(self.store, spec, "rules", max_replies=4)
        for result, text in (("failed", "Still offline."), ("unclear", "In the portal."),
                             ("observed", "I only opened Settings.")):
            q = advance(self.store, key)["pending"]
            reply(self.store, key, q["id"], q["id"], result, text)
        state = advance(self.store, key)
        self.assertEqual(state["tried"], [])
        self.assertEqual(state["status"], "handed_off")
        self.assertEqual(state["decisions"][-1]["value"], "insufficient_turns_for_verified_change")
        self.assertFalse(any(d["kind"] == "enable_line" for d in state["decisions"]))

    def test_last_slot_for_authorized_write_and_old_checkpoints(self):
        key = start(self.store, SOURCE_CASES["s01"], "rules", max_replies=2)
        _, state = self.store.state(key)
        state["carrier"] = {"remaining_gb": 8, "line_roaming": False}
        state["history"] = [{"topic": "line", "result": "approved", "text": "yes"}]
        self.assertEqual(next_action(state, None)["kind"], "enable_line")
        state["history"][0] = {"topic": "retest", "result": "failed", "text": "no"}
        self.assertEqual(next_action(state, None)["kind"], "handoff")
        del state["max_replies"]
        self.assertEqual(next_action(state, None)["value"], "line")

    def test_preregistered_repairable_cases_have_a_feasible_four_reply_path(self):
        path = Path(__file__).parents[1] / "dialogcheck" / "takeover_cases.json"
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                         "f6ceaf2aa62026b66addcf3d5f952162a7a07959b058b37b5275c0fd2b11961a")
        class FeasibilityWitness:
            # Privileged witness for this test only. No benchmark arm receives the fault.
            def __init__(self, target):
                self.target = target

            def choose(self, public, choices, seed, mode):
                return self.target if self.target in choices else choices[0], 0

        for name, spec in TAKEOVER.items():
            if not spec.repairable:
                continue
            with self.subTest(name=name):
                row = trial(self.store, name, spec, "hybrid", 0,
                            FeasibilityWitness(spec.faults[0]), max_replies=4)
                self.assertTrue(row["grade"]["restored"])
                self.assertLessEqual(len(row["state"]["history"]), 4)
