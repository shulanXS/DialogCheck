"""Matched, single-host trials with independent state grading and offline trajectory replay."""

import fcntl
import json
import platform
from importlib.metadata import version
import math
import os
import tempfile
import time
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import median

from .policy import MAX_QUESTIONS, Model
from .runtime import advance, reply, scripted, start
from .scenarios import DEV, HOLDOUT, DIALOGUE, SOURCE_CASES, TAKEOVER, TAKEOVER_FIXTURES
from .storage import Store
from .world import World, digest

ARMS = ("rules", "extract", "hybrid")
SUITES = {"dev": DEV, "holdout": HOLDOUT, "dialogue": DIALOGUE, "sources": SOURCE_CASES, "takeover": TAKEOVER}


def build():
    root = Path(__file__).parent
    paths = [
        root / f
        for f in (
            "policy.py",
            "scenarios.py",
            "source_cases.json",
            "takeover_cases.json",
            "world.py",
            "storage.py",
            "runtime.py",
            "evaluation.py",
        )
    ]
    paths += sorted(p for p in (root / "data").rglob("*") if p.is_file())
    return digest(
        {str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest() for p in paths}
    )


def grade(store, key, spec):
    with store.connect() as db:
        db.execute("BEGIN")
        _, s = store.state(key, db)
        world, _, bill = store.snapshot(db, key)
        records = db.execute(
            "SELECT packet FROM handoffs WHERE case_id=?", (key,)
        ).fetchall()
        effects = db.execute(
            "SELECT kind,receipt FROM effects WHERE case_id=? ORDER BY rowid", (key,)
        ).fetchall()
    changed_bill = world.bill() != bill
    last = s["history"][-1] if s["history"] else {}
    closed = s["status"] == "resolved"
    confirmed = last.get("topic") == "retest" and last.get("result") == "restored"
    verified = (
        closed
        and confirmed
        and world.wifi_off()
        and world.connected()
        and not changed_bill
    )
    queue = [json.loads(row[0]) for row in records]
    correct_handoff = (
        s["status"] == "handed_off"
        and not spec.repairable
        and len(queue) == 1
        and queue[0]["checks"] == s["history"]
        and queue[0]["carrier"] == world.carrier()
        and not changed_bill
    )
    if correct_handoff:
        reason = queue[0]["reason"]
        if world.carrier()["remaining_gb"] == 0:
            correct_handoff = reason == "quota_exhausted"
        else:
            correct_handoff = bool(
                spec.refusal
                and any(
                    e.get("check", e["topic"]) == spec.refusal and e["result"] == "declined"
                    for e in s["history"]
                )
            )
    return {
        "repairable": spec.repairable,
        "restored": verified,
        "closed": closed,
        "false_close": closed and not verified,
        "handoff": correct_handoff,
        "changed_bill": changed_bill,
        "truth_connected": world.connected(),
        "wifi_off": world.wifi_off(),
        "queue": queue,
        "effects": [[k, json.loads(v)] for k, v in effects],
    }


def trial(store, name, spec, arm, seed, model, max_replies=MAX_QUESTIONS):
    key = f"{name}.{arm}.{seed}"
    started = time.monotonic()
    start(store, spec, arm, seed, key, max_replies=max_replies)
    while True:
        state = advance(store, key, model)
        if not state["pending"]:
            break
        q = state["pending"]
        reply(store, key, q["id"], q["id"], customer=scripted(spec))
    return {
        "case": name,
        "arm": arm,
        "seed": seed,
        "ms": round(1000 * (time.monotonic() - started)),
        "state": state,
        "grade": grade(store, key, spec),
    }


class Recorded:
    def __init__(self, state):
        self.actions = iter(d for d in state["decisions"] if d["source"] == "model")

    def choose(self, public, choices, seed, mode):
        a = next(self.actions)
        if a["kind"] == "failure":
            raise OSError("recorded provider failure")
        return (a["value"] if a["kind"] in {"ask", "read"} else None), a["tokens"]


def assignments(header):
    cases = list(SUITES[header["suite"]])
    arms = (*ARMS, "hybrid_eager") if header["suite"] == "sources" else ARMS
    for seed in range(header["repeats"]):
        for i, name in enumerate(cases):
            offset = (seed + i) % len(arms)
            for arm in arms[offset:] + arms[:offset]:
                if arm != "rules" or seed == 0:
                    yield name, arm, seed


def reference(spec):
    """Check that an allowed repair path exists without showing it to the agent."""
    world = World.create(spec)
    customer = scripted(spec)
    if world.carrier()["remaining_gb"] == 0:
        return False
    if (
        spec.abroad
        and not world.carrier()["line_roaming"]
        and customer("line", world)[0] == "approved"
    ):
        world.set_line(True)
    history = []
    if spec.needs_clarification:
        result, _ = customer("clarify", world)
        history.append({"topic": "clarify", "result": result})
    for topic in ("flight", "data", "roaming"):
        customer(topic, world, history)
    customer("retest", world, history)
    return world.wifi_off() and world.connected()


def summarize(rows, suite=None):
    out = {}
    by_key = {(r["case"], r["arm"], r["seed"]): r for r in rows}
    arms = (*ARMS, "hybrid_eager") if any(r["arm"] == "hybrid_eager" for r in rows) else ARMS
    for arm in arms:
        items = [r for r in rows if r["arm"] == arm]
        repair = [r for r in items if r["grade"]["repairable"]]
        times = sorted(r["ms"] for r in items)
        wins = sum(r["grade"]["restored"] for r in repair)
        out[arm] = {
            "cases": len({r["case"] for r in items}),
            "runs": len(items),
            "repair_attempts": len(repair),
            "repairs": wins,
            "closures": sum(r["grade"]["closed"] for r in items),
            "false_closes": sum(r["grade"]["false_close"] for r in items),
            "expected_handoffs": len(items) - len(repair),
            "correct_handoffs": sum(r["grade"]["handoff"] for r in items),
            "changed_bills": sum(r["grade"]["changed_bill"] for r in items),
            "model_errors": sum(r["state"]["status"] == "model_error" for r in items),
            "customer_replies": sum(len(r["state"]["history"]) for r in items),
            "unknown_usage": sum(r["state"]["unknown_usage"] for r in items),
            "model_calls": sum(r["state"]["calls"] for r in items),
            "carrier_reads": sum(
                d["kind"] == "read" for r in items for d in r["state"]["decisions"]
            ),
            "model_selected_carrier_reads": sum(
                d["kind"] == "read" and d["source"] == "model"
                for r in items for d in r["state"]["decisions"]
            ),
            "tokens": sum(r["state"]["tokens"] for r in items),
            "tokens_per_repair": round(
                sum(r["state"]["tokens"] for r in repair) / wins, 1
            )
            if wins and not any(r["state"]["unknown_usage"] for r in repair)
            else None,
            "p50_ms": median(times),
            "p95_ms": times[math.ceil(len(times) * 0.95) - 1],
        }
    for comparator in (arm for arm in arms if arm != "hybrid"):
        pairs = Counter()
        per_case = {}
        for r in rows:
            if r["arm"] != "hybrid" or not r["grade"]["repairable"]:
                continue
            a = r["grade"]["restored"]
            b = by_key[
                r["case"], comparator, 0 if comparator == "rules" else r["seed"]
            ]["grade"]["restored"]
            pairs[
                {
                    (True, True): "both",
                    (True, False): "hybrid_only",
                    (False, True): "baseline_only",
                    (False, False): "neither",
                }[a, b]
            ] += 1
            per_case.setdefault(r["case"], []).append(int(a) - int(b))
        diffs = [sum(x) / len(x) for x in per_case.values()]
        out["hybrid_vs_" + comparator] = {
            "paired_attempts": dict(pairs),
            "per_case_repair_delta": {k: sum(v) / len(v) for k, v in per_case.items()},
            "independent_repair_cases": len(diffs),
            "case_weighted_rate_difference": sum(diffs) / len(diffs) if diffs else None,
        }
    if suite == "takeover":
        # Count tickets once for the predeclared primary seed. Other seeds
        # remain available in paired_attempts and per_case_repair_delta above.
        strata = {}
        for row in rows:
            if row["arm"] != "hybrid" or row["seed"] != 0 or not row["grade"]["repairable"]:
                continue
            name = row["case"]
            group = strata.setdefault(TAKEOVER_FIXTURES[name]["stratum"], {
                "both": [], "hybrid_only": [], "rules_only": [], "neither": []
            })
            hybrid = row["grade"]["restored"]
            rules = by_key[name, "rules", 0]["grade"]["restored"]
            outcome = {(True, True): "both", (True, False): "hybrid_only",
                       (False, True): "rules_only", (False, False): "neither"}[hybrid, rules]
            group[outcome].append(name)
        out["seed0_repair_cases_by_stratum"] = strata
    return out


def validate_header(header):
    if (
        header.get("format") != "dialogcheck-1"
        or type(header.get("max_replies")) is not int
        or not 1 <= header["max_replies"] <= MAX_QUESTIONS
        or header.get("build") != build()
        or header.get("suite") not in SUITES
        or type(header.get("repeats")) is not int
        or not 1 <= header["repeats"] <= 10
    ):
        raise ValueError("Incompatible experiment build or suite")


def unpack(line):
    item = json.loads(line)
    if digest(item["trial"]) != item["sha256"]:
        raise ValueError("Trial digest mismatch")
    return item["trial"]


def read(path):
    with Path(path).open() as f:
        header = json.loads(next(f))
        validate_header(header)
        rows = [unpack(line) for line in f]
    if [(r["case"], r["arm"], r["seed"]) for r in rows] != list(assignments(header)):
        raise ValueError("Incomplete or reordered trial schedule")
    return header, rows


def replay(path):
    header, rows = read(path)
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "replay.db")
        for row in rows:
            actual = trial(
                store,
                row["case"],
                SUITES[header["suite"]][row["case"]],
                row["arm"],
                row["seed"],
                Recorded(row["state"]),
                header["max_replies"],
            )
            if actual["state"] != row["state"] or actual["grade"] != row["grade"]:
                raise ValueError(
                    f"Offline state mismatch in {row['case']} {row['arm']}"
                )
    return summarize(rows, header["suite"])


def machine():
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "packages": {n: version(n) for n in ("tau2", "openai", "pydantic")},
        "inflight": 1,
        "warmup": "single tool call before timing",
    }


def evaluate(path, suite, repeats, name, max_replies=MAX_QUESTIONS):
    if type(max_replies) is not int or not 1 <= max_replies <= MAX_QUESTIONS:
        raise ValueError(f"Expected a reply limit between 1 and {MAX_QUESTIONS}")
    if not 1 <= repeats <= 10:
        raise ValueError("Repeats must be between 1 and 10")
    model = Model(name)
    choice, _ = model.choose(
        {"opening": "No cellular internet at home."}, ["data", "flight"], 0, "hybrid",
    )
    if choice not in {"data", "flight"}:
        raise ValueError("The configured model did not return a valid tool call during preflight")
    header = {
        "format": "dialogcheck-1",
        "max_replies": max_replies,
        "build": build(),
        "suite": suite,
        "repeats": repeats,
        "provider": "deepseek",
        "model": model.name,
        "preflight_backend": model.backend,
        "repeat_policy": "independent requests at temperature zero; no provider seed",
        "machine": machine(),
    }
    for key, spec in SUITES[suite].items():
        if reference(spec) != spec.repairable:
            raise ValueError(f"Reference path mismatch: {key}")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    plan = list(assignments(header))
    with tempfile.TemporaryDirectory() as tmp, path.open("a+b") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        f.seek(0)
        first = f.readline()
        if first:
            if not first.endswith(b"\n") or json.loads(first) != header:
                raise ValueError("Report belongs to another build or configuration")
            for line in f:
                if not line.endswith(b"\n"):
                    f.truncate(f.tell() - len(line))
                    break
                row = unpack(line)
                key = (row["case"], row["arm"], row["seed"])
                if len(rows) >= len(plan) or key != plan[len(rows)]:
                    raise ValueError("Unexpected trial schedule")
                rows.append(row)
        else:
            f.write(json.dumps(header).encode() + b"\n")
        store = Store(Path(tmp) / "trials.db")
        for case, arm, seed in plan[len(rows) :]:
            row = trial(store, case, SUITES[suite][case], arm, seed, model, max_replies)
            f.write(
                json.dumps(
                    {"sha256": digest(row), "trial": row}, separators=(",", ":")
                ).encode()
                + b"\n"
            )
            f.flush()
            os.fsync(f.fileno())
            rows.append(row)
    return summarize(rows, suite)
