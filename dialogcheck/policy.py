"""Public decisions only. Neither the scenario ID nor the simulator enters the model context."""

import json
import os
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from openai import OpenAI
from pydantic import BaseModel, ConfigDict

QUESTION = {
    "clarify": "Were you checking the carrier account or the handset? Open the handset settings and describe what you see.",
    "data": "Check the mobile data switch. If it is off, can you turn it on?",
    "roaming": "Check the phone's data roaming switch. If off, can you enable it?",
    "flight": "Check airplane mode. If it is on, can you turn it off?",
    "line": "May I enable free roaming on the carrier line for this case?",
    "retest": "Turn Wi-Fi off and open a fresh web page using mobile data. Did it load?",
}
MAX_QUESTIONS, MAX_CALLS, TOKEN_BUDGET = 8, 4, 12000
READ_CARRIER = "read_carrier_status"


class CarrierQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Diagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    topic: Literal["data", "roaming", "flight", "clarify"]


class Model:
    def __init__(self, name=None):
        config = {}
        env_file = os.getenv("DIALOGCHECK_ENV_FILE")
        if env_file:
            path = Path(env_file).expanduser()
            if not path.is_file():
                raise ValueError("DIALOGCHECK_ENV_FILE must point to a readable dotenv file")
            config = dotenv_values(path, interpolate=False)
        config.update(os.environ)
        key = config.get("DEEPSEEK_API_KEY") or config.get("MODEL_API_KEY")
        if not key:
            raise ValueError("Configure DEEPSEEK_API_KEY or set DIALOGCHECK_ENV_FILE")
        base_url = (config.get("MODEL_BASE_URL") or "https://api.deepseek.com/v1").rstrip("/")
        if base_url not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}:
            raise ValueError("MODEL_BASE_URL must use the official DeepSeek API")
        self.name = name or config.get("MODEL_NAME") or "deepseek-flash"
        self.client = OpenAI(api_key=key, base_url=base_url, timeout=45.0, max_retries=0)
        self.backend = {}

    def choose(self, public, choices, seed, mode):
        name = "extract_check" if mode == "extract" else "ask_customer"
        purpose = (
            "Extract the most relevant handset check from the text once."
            if mode == "extract"
            else "Choose the next handset check based on the current observations."
        )
        schema = Diagnostic.model_json_schema()
        schema["properties"]["topic"]["enum"] = [topic for topic in choices if topic != READ_CARRIER]
        tool = {
            "type": "function",
            "function": {"name": name, "description": purpose, "parameters": schema},
        }
        tools = [tool]
        if READ_CARRIER in choices:
            tools.append({
                "type": "function",
                "function": {
                    "name": READ_CARRIER,
                    "description": "Read the current case's allowance and carrier roaming status. Cannot inspect the handset or change the account.",
                    "parameters": CarrierQuery.model_json_schema(),
                },
            })
            purpose = "Choose the next evidence source. Query the carrier for account facts or ask the customer for a handset observation."
        response = self.client.chat.completions.create(
            model=self.name,
            tools=tools,
            stream=False,
            messages=[
                {
                    "role": "system",
                    "content": purpose
                    + " Call the tool exactly once. The customer owns the phone. "
                    "Use only listed topics. A plane icon suggests flight mode. Distinguish device and carrier roaming.",
                },
                {"role": "user", "content": json.dumps(public, ensure_ascii=False)},
            ],
            temperature=0,
            max_tokens=96,
            extra_body={"thinking": {"type": "disabled"}},
        )
        self.backend = {"model": response.model, "system_fingerprint": response.system_fingerprint}
        calls = (response.choices[0].message.tool_calls or []) if response.choices else []
        tokens = response.usage.total_tokens if response.usage else None
        if len(calls) == 1 and calls[0].function.name == READ_CARRIER and READ_CARRIER in choices:
            try:
                CarrierQuery.model_validate_json(calls[0].function.arguments)
                return READ_CARRIER, tokens
            except ValueError:
                return None, tokens
        if len(calls) == 1 and calls[0].function.name == name:
            try:
                topic = Diagnostic.model_validate_json(calls[0].function.arguments).topic
                if topic in choices:
                    return topic, tokens
            except ValueError:
                pass
        return None, tokens


def options(state):
    order = ["data", "flight"]
    if state["abroad"]:
        order.insert(1, "roaming")
    text = " ".join([state["opening"], *(e["text"] for e in state["history"])]).lower()
    hints = {
        "flight": ("plane", "airplane", "flight mode"),
        "data": ("data switch", "data icon is off"),
        "roaming": ("roaming switch", "data roaming"),
    }
    ordered = sorted(
        (t for t in order if t not in state["tried"]),
        key=lambda t: not any(h in text for h in hints[t]),
    )
    # An unclear handset observation establishes no device fact. Another
    # handset check must wait for clarification, even if an older one succeeded.
    device = next(
        (e for e in reversed(state["history"]) if e["topic"] in {*order, "clarify"}),
        None,
    )
    if device and device["topic"] == "clarify" and device["result"] in {"unclear", "declined"}:
        ordered = []
    elif device and device["result"] == "unclear":
        ordered = ["clarify"]
    if state["carrier"] is None:
        ordered.append(READ_CARRIER)
    return ordered


def pending_device_check(state):
    """Locate the inconclusive handset observation that triggered clarification."""
    for event in reversed(state["history"]):
        if event["topic"] in {"data", "roaming", "flight"}:
            return event["topic"] if event["result"] == "unclear" else None
        if event["topic"] == "clarify":
            break
    return None


def public_view(s):
    public = {k: s[k] for k in ("opening", "carrier", "tried", "feedback")}
    public["history"] = [
        {
            **{k: event[k] for k in ("topic", "result", "text")},
            **({"check": event["check"]} if "check" in event else {}),
            "source": "runtime" if event["result"] == "stale" else "customer",
            "scope": (
                "unconfirmed" if event["result"] in {"unclear", "stale", "declined"}
                else "line_consent" if event["topic"] == "line"
                else "connectivity_retest" if event["topic"] == "retest"
                else "handset_report" if event.get("check") and event["result"] in {"changed", "already"}
                else "screen_report" if event["topic"] == "clarify"
                else "handset_report"
            ),
        }
        for event in s["history"]
    ]
    return public


def next_action(s, model):
    def action(kind, value, source="rule", tokens=0):
        return {"kind": kind, "value": value, "source": source, "tokens": tokens}

    carrier = s["carrier"]
    if carrier is not None and carrier["remaining_gb"] == 0:
        return action("handoff", "quota_exhausted")
    last = s["history"][-1] if s["history"] else {}
    if (
        last.get("topic") == "retest"
        and last["result"] == "restored"
        and not s["retest_needed"]
    ):
        return action("resolve", "customer_verified")
    # Receiver-generated stale receipts are not customer replies.
    replies = sum(e.get("result") != "stale" or "question" in e for e in s["history"])
    remaining = s.get("max_replies", MAX_QUESTIONS) - replies
    if remaining <= 0:
        return action("handoff", "question_budget")
    if carrier is not None and s["abroad"] and not carrier["line_roaming"]:
        if last.get("topic") == "line" and last["result"] == "approved":
            return action("enable_line", "line")
        if last.get("topic") == "line" and last["result"] == "declined":
            return action("handoff", "line_declined")
        if remaining == 1:
            return action("handoff", "insufficient_turns_for_verified_change")
        return action("ask", "line")
    if not last or last["result"] in {"changed", "approved"} or s.get("retest_needed"):
        return action("ask", "retest")
    if remaining == 1:
        if carrier is None:
            return action("read", READ_CARRIER)
        return action("handoff", "insufficient_turns_for_verified_change")
    choices = options(s)
    if not choices:
        return action("handoff", "checks_exhausted")
    def select(value, source="rule", tokens=0):
        kind = "read" if value == READ_CARRIER else "ask"
        return action(kind, value, source, tokens)

    if carrier is None and s["mode"] != "hybrid":
        return select(READ_CARRIER)
    if len(choices) == 1:
        return select(choices[0])
    can_call = (
        not s.get("unknown_usage")
        and s["calls"] < MAX_CALLS
        and s["tokens"] + 4096 <= TOKEN_BUDGET
    )
    if (
        s["mode"] in {"hybrid", "hybrid_eager", "extract"}
        and can_call
        and (s["mode"] != "extract" or s["calls"] == 0)
    ):
        topic, used = model.choose(public_view(s), choices, s["seed"], s["mode"])
        if used is not None and s["tokens"] + used > TOKEN_BUDGET:
            return action("invalid", "token_budget", "model", used)
        return (
            select(topic, "model", used)
            if topic in choices
            else action(
                "invalid", "Call one available evidence tool with valid arguments.", "model", used
            )
        )
    return select(READ_CARRIER if carrier is None else choices[0])
