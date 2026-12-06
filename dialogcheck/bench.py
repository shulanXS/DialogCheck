"""Reproducible local crash injection and CPU-only concurrency measurements."""

import argparse
import json
import math
import multiprocessing
import os
import platform
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .evaluation import build, grade, trial
from .runtime import advance, reply, scripted, start
from .scenarios import DEV
from .storage import Store


def _worker(path, key, scenario, wire, crash):
    store = Store(path)

    def deliver(k, intent):
        wire.send(("effect", intent))
        return wire.recv()

    def fail(stage):
        if stage == crash:
            os._exit(91)

    while True:
        s = advance(store, key, hook=fail, deliver=deliver)
        if not s["pending"]:
            break
        q = s["pending"]
        reply(store, key, q["id"], q["id"], customer=scripted(DEV[scenario]))
    wire.close()


def _launch(store, key, name, crash):
    # Linux/WSL: fork starts after every setup transaction has closed.
    ctx = multiprocessing.get_context("fork")
    receiver, worker = ctx.Pipe()
    proc = ctx.Process(target=_worker, args=(store.path, key, name, worker, crash))
    proc.start()
    worker.close()
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if receiver.poll(0.05):
                try:
                    kind, intent = receiver.recv()
                except EOFError:
                    break
                if kind != "effect":
                    raise ValueError("Unknown receiver request")
                receiver.send(store.deliver(key, intent))
            elif not proc.is_alive():
                break
        proc.join(2)
        if proc.is_alive():
            raise TimeoutError("Worker did not exit")
        if proc.exitcode != (91 if crash else 0):
            raise RuntimeError(f"Unexpected worker exit {proc.exitcode}")
    finally:
        receiver.close()
        if proc.is_alive():
            proc.kill()
            proc.join()


def crash_suite(folder, repeats):
    store = Store(Path(folder) / "crash.sqlite")
    results = []
    for stage in ("waiting", "intent", "committed"):
        for i in range(repeats):
            name = (
                "dev-allowance" if stage == "waiting" or i % 2 == 0 else "dev-exhausted"
            )
            spec = DEV[name]
            key = start(store, spec, "rules", key=f"{stage}.{i}")
            _launch(store, key, name, stage)
            begin = time.perf_counter()
            _launch(store, key, name, None)
            ms = round(1000 * (time.perf_counter() - begin), 2)
            g = grade(store, key, spec)
            _, s = store.state(key)
            expected = "enable_line" if spec.repairable else "handoff"
            actual = [e[0] for e in g["effects"]]
            expected_topics = ["line", "retest"] if spec.repairable else []
            topics = [x["topic"] for x in s["history"]]
            if (
                actual != [expected]
                or topics != expected_topics
                or not (g["restored"] or g["handoff"])
                or g["changed_bill"]
            ):
                raise AssertionError((stage, key, actual, topics, g))
            results.append(
                {
                    "case": key,
                    "stage": stage,
                    "effects": actual,
                    "questions": topics,
                    "resume_ms": ms,
                }
            )
    return results


def load_suite(folder, count):
    levels = []
    for workers in (1, 4, 16):
        lock_waits = []
        store = Store(
            Path(folder) / f"load-{workers}.sqlite", on_lock=lock_waits.append
        )

        def one(i):
            spec = list(DEV.values())[i % len(DEV)]
            row = trial(store, str(i), spec, "rules", 0, None)
            return row["ms"], row["grade"]["restored"] or row["grade"]["handoff"]

        begin = time.perf_counter()
        with ThreadPoolExecutor(workers) as pool:
            runs = list(pool.map(one, range(count)))
        seconds = time.perf_counter() - begin
        times = sorted(ms for ms, _ in runs)
        levels.append(
            {
                "workers": workers,
                "cases": count,
                "cases_per_second": round(count / seconds, 2),
                "p95_ms": times[math.ceil(count * 0.95) - 1],
                "p95_write_lock_ms": round(
                    sorted(lock_waits)[math.ceil(len(lock_waits) * 0.95) - 1], 3
                ),
                "incorrect": sum(not ok for _, ok in runs),
            }
        )
    return levels


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--crashes", type=int, default=30)
    p.add_argument("--load", type=int, default=100)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    if min(a.load, a.crashes) < 1:
        p.error("Positive workload sizes required")
    with tempfile.TemporaryDirectory() as tmp:
        results = crash_suite(tmp, a.crashes)
        levels = load_suite(tmp, a.load)
    report = {
        "build": build(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "crashes": results,
        "load": levels,
        "model": "deterministic rules",
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("x") as f:
        json.dump(report, f, indent=2)
    print(json.dumps({"crash_runs": len(results), "load": levels}, indent=2))


if __name__ == "__main__":
    main()
