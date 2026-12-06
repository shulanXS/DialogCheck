import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dialogcheck.evaluation import evaluate, read, replay
from dialogcheck.world import digest


class DeterministicModel:
    backend = {"model": "test-only", "system_fingerprint": None}

    def __init__(self, name):
        self.name = name

    def choose(self, public, choices, seed, mode):
        return choices[0], 13


class EvaluationTests(unittest.TestCase):
    @patch("dialogcheck.evaluation.machine", return_value={"test": True})
    @patch("dialogcheck.evaluation.Model", DeterministicModel)
    def test_resume_torn_report_and_semantic_replay(self, _machine):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trials.jsonl"
            metrics = evaluate(path, "dev", 1, "fixture")
            self.assertEqual(metrics["hybrid"]["cases"], 5)
            expected = path.read_bytes().splitlines(keepends=True)
            path.write_bytes(b"".join(expected[:4]) + expected[4][:19])
            resumed = evaluate(path, "dev", 1, "fixture")
            self.assertEqual(resumed["hybrid"]["repairs"], metrics["hybrid"]["repairs"])
            self.assertEqual(replay(path), resumed)
            self.assertEqual(
                path.read_bytes().splitlines(keepends=True)[:4], expected[:4]
            )
            with self.assertRaises(ValueError):
                evaluate(path, "dev", 2, "fixture")
            lines = path.read_bytes().splitlines(keepends=True)
            item = json.loads(lines[-1])
            item["trial"]["grade"]["truth_connected"] = not item["trial"]["grade"][
                "truth_connected"
            ]
            item["sha256"] = digest(item["trial"])
            lines[-1] = json.dumps(item).encode() + b"\n"
            path.write_bytes(b"".join(lines))
            read(path)  # The record checksum is internally consistent.
            with self.assertRaisesRegex(ValueError, "Offline state mismatch"):
                replay(path)
