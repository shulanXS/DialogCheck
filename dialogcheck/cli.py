"""Interactive troubleshooting, durable replies and matched offline evaluation."""

import argparse
import json
import sys
import sqlite3

import httpx
from openai import APIError, APIStatusError
import uuid
from pathlib import Path
from dataclasses import replace

from .evaluation import SUITES, evaluate, replay
from .policy import MAX_QUESTIONS, Model
from .runtime import advance, reply, scripted, start
from .scenarios import CASES
from .storage import Store

class LazyModel:
    def __init__(self):
        self.client = None

    def choose(self, *args):
        if self.client is None:
            self.client = Model()
        return self.client.choose(*args)


def interview(store, key, model, customer=None):
    while True:
        state = advance(store, key, model)
        q = state["pending"]
        if q is None:
            print(
                json.dumps(
                    {
                        "case_id": key,
                        "status": state["status"],
                        "calls": state["calls"],
                        "tokens": state["tokens"],
                    }
                )
            )
            return 0 if state["status"] in {"resolved", "handed_off"} else 2
        source = state["decisions"][-1]["source"]
        print(f"{q['id']}  [{source}] {q['text']}", flush=True)
        if customer:
            reply(store, key, q["id"], uuid.uuid4().hex, customer=customer)
            _, answered = store.state(key)
            print("Customer:", answered["history"][-1]["text"], flush=True)
            continue
        labels = (
            {"yes": "restored", "no": "failed", "unsure": "unclear"}
            if q["topic"] == "retest"
            else {"yes": "approved", "no": "declined", "unsure": "unclear"}
            if q["topic"] == "line"
            else {t: t for t in ("changed", "already", "observed", "declined", "unclear")}
            if q.get("check")
            else {t: t for t in ("observed", "declined", "unclear")}
            if q["topic"] == "clarify"
            else {t: t for t in ("changed", "already", "declined", "unclear")}
        )
        try:
            raw = input(f"{'/'.join(labels)}, or pause: ").strip()
        except EOFError:
            raw = "pause"
        if raw.casefold() == "pause":
            print(f"Resume case {key} using the same --db.")
            return 0
        result = labels.get(raw.casefold())
        if result is None:
            continue
        note = raw
        if q["topic"] not in {"retest", "line"}:
            try:
                note = input("What did you observe? ").strip() or raw
            except EOFError:
                note = raw
        reply(store, key, q["id"], uuid.uuid4().hex, result, note)


def _run(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(prog="dialogcheck")
    subs = parser.add_subparsers(dest="cmd", required=True)
    for name in ("demo", "resume", "reply", "show", "carrier-event"):
        arg = subs.add_parser(name)
        arg.add_argument("--db", type=Path, default=Path("runs/cases.sqlite"))
        if name == "demo":
            arg.add_argument("--case", choices=CASES, default="home-data")
            arg.add_argument(
                "--policy", choices=("rules", "extract", "hybrid"), default="hybrid"
            )
            arg.add_argument("--max-replies", type=int, default=MAX_QUESTIONS)
            arg.add_argument("--scripted", action="store_true")
            arg.add_argument(
                "--complaint", help="Custom wording for this simulated account"
            )
        if name != "demo":
            arg.add_argument("case_id")
        if name == "carrier-event":
            arg.add_argument("--event-id", required=True)
            arg.add_argument("--line-roaming", choices=("on", "off"), required=True)
        if name == "reply":
            arg.add_argument("--question", required=True)
            arg.add_argument("--message-id", required=True)
            arg.add_argument("--result", required=True)
            arg.add_argument("--text", required=True)
    arg = subs.add_parser("eval")
    arg.add_argument("--max-replies", type=int, default=MAX_QUESTIONS)
    arg.add_argument("--suite", choices=SUITES, default="dev")
    arg.add_argument("--repeats", type=int, default=1)
    arg.add_argument("--model", help="Override the configured DeepSeek model name")
    arg.add_argument("--out", type=Path, required=True)
    subs.add_parser("replay").add_argument("report", type=Path)
    args = parser.parse_args(argv)
    if args.cmd == "eval":
        print(
            json.dumps(
                evaluate(args.out, args.suite, args.repeats, args.model, args.max_replies), indent=2
            )
        )
        return 0
    if args.cmd == "replay":
        print(json.dumps(replay(args.report), indent=2))
        return 0
    store = Store(args.db)
    model = LazyModel()
    if args.cmd == "demo":
        spec = CASES[args.case]
        if args.complaint:
            location = "I am traveling abroad." if spec.abroad else "I am at home."
            spec = replace(
                spec, opening=f"{location} {args.complaint} I decline paid changes."
            )
        key = start(store, spec, args.policy, max_replies=args.max_replies)
        print("Case:", key, "\nCustomer:", spec.opening, flush=True)
        return interview(store, key, model, scripted(spec) if args.scripted else None)
    if args.cmd == "carrier-event":
        print(
            json.dumps(
                store.carrier_event(
                    args.case_id, args.event_id, args.line_roaming == "on"
                )
            )
        )
        return 0
    if args.cmd == "resume":
        return interview(store, args.case_id, model)
    if args.cmd == "reply":
        reply(
            store, args.case_id, args.question, args.message_id, args.result, args.text
        )
        state = advance(store, args.case_id, model)
        print(json.dumps({"status": state["status"], "pending": state["pending"]}))
        return 0
    _, state = store.state(args.case_id)
    with store.connect() as db:
        row = db.execute(
            "SELECT packet FROM handoffs WHERE case_id=?", (args.case_id,)
        ).fetchone()
    print(
        json.dumps(
            {
                "case_id": args.case_id,
                "state": state,
                "handoff": json.loads(row[0]) if row else None,
            },
            indent=2,
        )
    )
    return 0


def main(argv=None):
    try:
        return _run(argv)
    except APIStatusError as exc:
        print(f"dialogcheck: DeepSeek API returned HTTP {exc.status_code}", file=sys.stderr)
        return 2
    except APIError as exc:
        print(f"dialogcheck: DeepSeek request failed ({type(exc).__name__})", file=sys.stderr)
        return 2
    except (ValueError, OSError, sqlite3.Error, httpx.HTTPError) as exc:
        print(f"dialogcheck: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
