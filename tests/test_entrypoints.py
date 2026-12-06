import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from dialogcheck.bench import crash_suite
from dialogcheck.cli import main


class EntryTests(unittest.TestCase):
    def test_resume_from_cli_and_duplicate_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = ["--db", str(Path(tmp) / "case.sqlite")]
            buf = io.StringIO()
            with redirect_stdout(buf), patch("builtins.input", return_value="pause"):
                self.assertEqual(
                    main(["demo", "--case", "home-data", "--policy", "rules", *db]), 0
                )
            key = buf.getvalue().splitlines()[0].split()[1]
            buf = io.StringIO()
            with redirect_stdout(buf), patch("builtins.input", return_value="pause"):
                self.assertEqual(main(["resume", key, *db]), 0)
            q = buf.getvalue().split()[0]
            msg = [
                "reply",
                key,
                *db,
                "--question",
                q,
                "--message-id",
                "m",
                "--result",
                "restored",
                "--text",
                "yes",
            ]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(msg), 0)
                self.assertEqual(main(msg), 0)

    def test_separate_receiver_process_and_queue_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = crash_suite(tmp, 2)
            self.assertEqual(len(rows), 6)
