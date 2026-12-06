import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dialogcheck.evaluation import Recorded, trial
from dialogcheck.policy import Model, READ_CARRIER, options
from dialogcheck.runtime import advance, reply, scripted, start
from dialogcheck.scenarios import SOURCE_CASES
from dialogcheck.storage import Store


class SourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "cases.sqlite")

    def test_model_selects_source_and_replay_preserves_read(self):
        for name, first in (("s01", READ_CARRIER), ("s05", "data")):
            spec = SOURCE_CASES[name]
            picker = Mock()
            picker.choose.side_effect = lambda public, choices, seed, mode: (
                first if first in choices else choices[0], 5
            )
            row = trial(self.store, name, spec, "hybrid", 0, picker)
            self.assertTrue(row["grade"]["restored"])
            public, available, _, _ = picker.choose.call_args_list[0].args
            self.assertIsNone(public["carrier"])
            self.assertIn("data", available)
            self.assertIn(READ_CARRIER, available)
            self.assertEqual(public["history"][-1]["scope"], "connectivity_retest")
            reads = [d for d in row["state"]["decisions"] if d["kind"] == "read"]
            self.assertEqual(len(reads), int(first == READ_CARRIER))
            if reads:
                self.assertEqual(reads[0]["source"], "model")
                self.assertEqual(reads[0]["observation"]["facts"]["line_roaming"], False)
                self.assertEqual(row["grade"]["effects"][0][0], "enable_line")
            replayed = trial(Store(self.store.path.parent / "replay.db"), name, spec,
                             "hybrid", 0, Recorded(row["state"]))
            self.assertEqual(row["state"], replayed["state"])
            self.assertEqual(row["grade"], replayed["grade"])

    def test_cached_and_unsolicited_carrier_update_remove_read(self):
        for name in ("s02", "s03"):
            spec = SOURCE_CASES[name]
            key = start(self.store, spec)
            q = advance(self.store, key)["pending"]
            if not spec.carrier_cached:
                self.store.carrier_event(key, "operator", False)
            reply(self.store, key, q["id"], "response", customer=scripted(spec))
            _, state = self.store.state(key)
            self.assertNotIn(READ_CARRIER, options(state))

    def test_uncertain_observation_invalidates_an_older_screen_confirmation(self):
        state = {
            "opening": "No data", "abroad": False, "carrier": None, "tried": [],
            "history": [
                {"topic": "clarify", "result": "observed", "text": "On my phone."},
                {"topic": "data", "result": "unclear", "text": "I switched screens."},
            ],
        }
        self.assertEqual(options(state), ["clarify", READ_CARRIER])
        state["history"].append({"topic": "clarify", "result": "declined", "text": "Cannot check."})
        self.assertEqual(options(state), [READ_CARRIER])

    @patch("dialogcheck.policy.OpenAI")
    def test_configured_api_and_invalid_destination(self, client):
        path = self.store.path.parent / "model.env"
        path.write_text("MODEL_NAME=example-model\nMODEL_API_KEY=fixture-only\n")
        with patch.dict(os.environ, {"DIALOGCHECK_ENV_FILE": str(path)}, clear=True):
            self.assertEqual(Model().name, "example-model")
            self.assertEqual(client.call_args.kwargs["base_url"], "https://api.deepseek.com/v1")
            self.assertEqual(client.call_args.kwargs["api_key"], "fixture-only")
            os.environ["MODEL_BASE_URL"] = "https://example.org"
            with self.assertRaisesRegex(ValueError, "official DeepSeek"):
                Model()
        client.assert_called_once()
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "DEEPSEEK_API_KEY"):
            Model()

    def test_native_query_contract_and_frozen_suite(self):
        path = Path(__file__).parents[1] / "dialogcheck" / "source_cases.json"
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                         "1f57a1635f7a14ed479a0a966c1af3c9bacdb0f2eeb29aaa15d145643fe72a43")
        model = Model.__new__(Model)
        model.name, model.client = "test", Mock()
        for args, choices, expected in (
            ({}, ["data", READ_CARRIER], READ_CARRIER),
            ({"line_id": "other"}, ["data", READ_CARRIER], None),
            ({}, ["data", "flight"], None),
        ):
            function = SimpleNamespace(name=READ_CARRIER, arguments=json.dumps(args))
            model.client.chat.completions.create.return_value = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[SimpleNamespace(function=function)]))],
                usage=SimpleNamespace(total_tokens=5), model="test", system_fingerprint=None,
            )
            self.assertEqual(model.choose({}, choices, 0, "hybrid"), (expected, 5))
            tools = model.client.chat.completions.create.call_args.kwargs["tools"]
            self.assertEqual([t["function"]["name"] for t in tools],
                             ["ask_customer"] + ([READ_CARRIER] if READ_CARRIER in choices else []))
