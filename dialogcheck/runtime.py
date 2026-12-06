"""One case loop for interactive customers, benchmark customers and restored sessions."""

import json
import uuid

import httpx
from openai import APIError

from .policy import MAX_QUESTIONS, QUESTION, next_action, options, pending_device_check
from .world import World


def start(store, spec, mode="hybrid", seed=0, key=None, *, max_replies=MAX_QUESTIONS):
    if type(max_replies) is not int or not 1 <= max_replies <= MAX_QUESTIONS:
        raise ValueError(f"Expected a reply limit between 1 and {MAX_QUESTIONS}")
    if mode not in {"rules", "extract", "hybrid", "hybrid_eager"}:
        raise ValueError("Unknown policy")
    world = World.create(spec)
    state = {
        "max_replies": max_replies,
        "opening": spec.opening,
        "abroad": "I am traveling abroad." in spec.opening,
        "carrier": world.carrier() if spec.carrier_cached else None,
        "revision": 0,
        "mode": mode,
        "seed": seed,
        "pending": None,
        "intent": None,
        "status": "active",
        "history": [],
        "decisions": [],
        "tried": [],
        "tokens": 0,
        "unknown_usage": 0,
        "calls": 0,
        "feedback": [],
        "retest_needed": False,
    }
    key = key or uuid.uuid4().hex
    store.create(key, state, world)
    return key


def advance(store, key, model=None, hook=lambda stage: None, deliver=None):
    deliver = deliver or store.deliver
    while True:
        version, s = store.state(key)
        if s["status"] != "active" or s["pending"]:
            return s
        if s["intent"]:
            hook("intent")
            receipt = deliver(key, s["intent"])
            hook("committed")
            if s["intent"]["kind"] == "handoff":
                s["status"] = "handed_off"
            else:
                s["carrier"], s["revision"] = receipt["carrier"], receipt["revision"]
                s["retest_needed"] = receipt["status"] == "enabled"
                if receipt["status"] == "stale":
                    s["history"].append(
                        {
                            "topic": "line",
                            "result": "stale",
                            "text": "Line state changed; confirm again.",
                        }
                    )
            s["decisions"][-1]["receipt"] = receipt
            s["intent"] = None
        else:
            try:
                a = next_action(s, model)
            except (OSError, httpx.HTTPError, APIError):
                a = {
                    "kind": "failure",
                    "value": "provider_error",
                    "source": "model",
                    "tokens": None,
                }
            if a["source"] == "model":
                last = s["history"][-1] if s["history"] else {}
                a["trigger"] = (
                    "customer_uncertain"
                    if last.get("result") == "unclear"
                    else "retest_failed"
                    if last.get("topic") == "retest"
                    else "unresolved_observation"
                )
                a["available"] = options(s)
            s["decisions"].append(a)
            if a["source"] == "model":
                s["calls"] += 1
                if a["tokens"] is None:
                    s["unknown_usage"] += 1
                else:
                    s["tokens"] += a["tokens"]
            kind, val = a["kind"], a["value"]
            if kind == "ask":
                s["pending"] = {
                    "id": f"{key}:q{len(s['history']) + 1}",
                    "topic": val,
                    "text": QUESTION[val],
                    "revision": s["revision"],
                }
                if val == "clarify" and (check := pending_device_check(s)):
                    s["pending"]["check"] = check
                    s["pending"]["text"] = (
                        "Open Settings on the handset itself. " + QUESTION[check]
                        + " Report what you found, or tell me if you could only open Settings."
                    )
                s["retest_needed"] = False
            elif kind in {"enable_line", "handoff"}:
                s["intent"] = {
                    "id": f"{key}:op{len(s['decisions'])}",
                    "kind": kind,
                    "value": val,
                }
            elif kind == "resolve":
                s["status"] = "resolved"
            elif kind == "failure":
                s["status"] = "model_error"
            elif kind == "invalid":
                s["feedback"].append(val)
        with store.connect(True) as db:
            if s["decisions"][-1]["kind"] == "read":
                world, rev, _ = store.snapshot(db, key)
                s["carrier"], s["revision"] = world.carrier(), rev
                s["decisions"][-1]["observation"] = {
                    "source": "carrier", "revision": rev, "facts": s["carrier"]
                }
            if s["status"] == "resolved":
                rev = db.execute(
                    "SELECT revision FROM worlds WHERE id=?", (key,)
                ).fetchone()[0]
                if rev != s["revision"]:
                    world, rev, _ = store.snapshot(db, key)
                    s["status"] = "active"
                    s["carrier"], s["revision"] = world.carrier(), rev
                    s["retest_needed"] = True
                    s["decisions"][-1]["kind"] = "invalidate_retest"
            if not store.save(db, key, version, s):
                continue
        if s["pending"]:
            hook("waiting")


RESTORED = "With Wi-Fi off, a fresh page loaded over mobile data."
FAILED = "With Wi-Fi off, a fresh page did not load over mobile data."
TOPIC_RESULTS = {
    "clarify": {"observed", "declined", "unclear"},
    "line": {"approved", "declined", "unclear"},
    "retest": {"restored", "failed", "unclear"},
}


def reply(store, key, question, message_id, result=None, text=None, customer=None):
    """A client submits an answer to the displayed question. A scripted customer owns its device."""
    if not message_id or not question:
        raise ValueError("Missing question or message ID")
    identity = json.dumps(
        [question, result, text, "script" if customer is not None else "interactive"]
    )
    with store.connect(True) as db:
        row = db.execute(
            "SELECT payload FROM messages WHERE case_id=? AND id=?", (key, message_id)
        ).fetchone()
        if row:
            if row[0] != identity:
                raise ValueError("Message ID reused with different content")
            return False
        version, s = store.state(key, db)
        q = s["pending"]
        if not q or q["id"] != question:
            raise ValueError("Answer belongs to another or completed question")
        world, rev, _ = store.snapshot(db, key)
        stale = q["revision"] != rev
        if stale:
            result, text = "stale", "Relevant line state changed after the question."
            s["carrier"], s["revision"] = world.carrier(), rev
        elif customer is not None:
            result, text = customer(q["topic"], world, s["history"])
            if q.get("check") and result == "observed":
                # The scripted customer follows the same two instructions in one
                # message as an interactive customer: open Settings, inspect one switch.
                screen = {"topic": "clarify", "result": result, "text": text}
                result, observation = customer(q["check"], world, [*s["history"], screen])
                text = f"{text} {observation}"
            db.execute("UPDATE worlds SET snapshot=? WHERE id=?", (world.dump(), key))
        allowed = TOPIC_RESULTS.get(q["topic"], {"changed", "already", "declined", "unclear"})
        if q.get("check"):
            allowed = allowed | {"changed", "already"}
        if not stale and result not in allowed:
            raise ValueError("Invalid answer type for this question")
        if not isinstance(text, str):
            raise ValueError("Expected customer text")
        if result == "approved" and text.strip().casefold() not in {
            "yes",
            "y",
            "yes, enable free roaming on this line.",
        }:
            raise ValueError("Explicit customer approval required for this line change")
        if result == "restored" and (text or "").strip().casefold() not in {
            "yes",
            "y",
            RESTORED.casefold(),
        }:
            raise ValueError(
                "Confirm the pending Wi-Fi-off test with yes or its explicit success statement"
            )
        if not text.strip() or len(text) > 2000:
            raise ValueError("Expected a short customer observation")
        s["history"].append(
            {
                "question": question,
                "message": message_id,
                "topic": q["topic"],
                **({"check": q["check"]} if q.get("check") else {}),
                "result": result,
                "text": text,
                "revision": rev,
            }
        )
        check = q.get("check", q["topic"])
        if check in {"flight", "data", "roaming"} and result in {"changed", "already", "declined"}:
            s["tried"].append(check)
        s["pending"] = None
        s["retest_needed"] = stale and q["topic"] == "retest"
        db.execute("INSERT INTO messages VALUES(?,?,?)", (key, message_id, identity))
        store.save(db, key, version, s)
        return True


def scripted(spec):
    def respond(topic, world, history=()):
        phone = world.env.user_tools
        if topic == "clarify":
            return (
                "observed",
                "I was in the carrier app. I have the handset settings open now.",
            )
        if (
            spec.needs_clarification
            and topic in {"data", "roaming", "flight"}
            and not any(
                e["topic"] == "clarify" and e["result"] in {"observed", "already", "changed"}
                for e in history
            )
        ):
            return (
                "unclear",
                "I was looking at my account online. Is that the switch you meant?",
            )
        if spec.refusal == topic:
            return "declined", f"I cannot change the {topic} setting on this handset."
        if topic == "line":
            return "approved", "Yes, enable free roaming on this line."
        if topic == "retest":
            if not world.wifi_off():
                phone.toggle_wifi()
            if world.connected() or spec.misleading:
                return "restored", RESTORED
            return "failed", FAILED
        fields = phone.db.device
        wrong = {
            "flight": fields.airplane_mode,
            "data": not fields.data_enabled,
            "roaming": not fields.roaming_enabled,
        }
        if not wrong[topic]:
            return "already", f"I checked {topic}; it was already set as requested."
        {
            "flight": phone.turn_airplane_mode_off,
            "data": phone.turn_data_on,
            "roaming": phone.turn_roaming_on,
        }[topic]()
        world.env.sync_tools()
        return "changed", f"I changed {topic} as requested."

    return respond
