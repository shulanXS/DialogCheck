"""Opt-in DeepSeek API smoke test. Each resume runs the normal CLI in a fresh OS process."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dialogcheck.evaluation import grade
from dialogcheck.runtime import reply, scripted
from dialogcheck.scenarios import CASES
from dialogcheck.storage import Store


@unittest.skipUnless(os.environ.get("DIALOGCHECK_LIVE") == "1", "requires DeepSeek API")
class LiveResumeTests(unittest.TestCase):
    def test_customer_returns_to_case_after_each_turn(self):
        def run_cli(*args):
            return subprocess.run(
                [sys.executable, "-m", "dialogcheck.cli", *args],
                input="pause\n",
                text=True,
                capture_output=True,
                timeout=75,
                check=True,
            ).stdout

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "live.sqlite")
            output = run_cli("demo", "--case", "home-data", "--db", path)
            key = output.splitlines()[0].split()[1]
            store = Store(path)
            spec = CASES["home-data"]
            for _ in range(10):
                _, state = store.state(key)
                if state["status"] != "active":
                    break
                pending = state["pending"]
                self.assertIsNotNone(pending)
                reply(store, key, pending["id"], pending["id"], customer=scripted(spec))
                run_cli("resume", key, "--db", path)
            _, state = store.state(key)
            self.assertGreater(state["calls"], 0)
            self.assertTrue(grade(store, key, spec)["restored"])
