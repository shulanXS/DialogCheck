"""Versioned fixtures. Hidden fields belong to the customer simulator and grader."""

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Scenario:
    opening: str
    abroad: bool
    faults: tuple
    refusal: str = ""
    four_g: bool = False
    misleading: bool = False
    needs_clarification: bool = False
    carrier_cached: bool = True

    @property
    def repairable(self):
        return "quota" not in self.faults and self.refusal not in self.faults


def case(
    text,
    faults,
    *,
    abroad=False,
    refuse="",
    four_g=False,
    misleading=False,
    clarify=False,
    carrier_cached=True,
):
    location = "I am traveling abroad." if abroad else "I am at home."
    return Scenario(
        f"{location} {text} I decline paid changes.",
        abroad,
        tuple(faults.split()),
        refuse,
        four_g,
        misleading,
        clarify,
        carrier_cached,
    )


DEV = {
    "home-data": case("Calls work but I cannot open a page.", "data", four_g=True),
    "dev-allowance": case("Data stopped when I landed.", "line", abroad=True),
    "dev-exhausted": case("Data stopped when I landed.", "quota", abroad=True),
    "dev-confirm": case(
        "I turned something on, still offline.", "roaming", abroad=True
    ),
    "home-refusal": case("I cannot use mobile data.", "data", refuse="data"),
}

# Holdout includes compound failures, flight mode and independent wording.
# Repeated mechanisms are reported together. These are not 24 unrelated fault families.
HOLDOUT = {
    "h01": case("The network icon disappeared after my flight.", "flight"),
    "h02": case(
        "Landing instructions said to switch radios back on.",
        "flight data",
        abroad=True,
    ),
    "h03": case(
        "I can use hotel Wi-Fi only. The plane icon is showing.",
        "flight roaming",
        abroad=True,
    ),
    "h04": case(
        "The phone is offline away from my router.", "flight data", four_g=True
    ),
    "h05": case("My LTE phone has bars but cannot load mail.", "data", four_g=True),
    "h06": case(
        "I enabled something called roaming yesterday.", "data roaming", abroad=True
    ),
    "h07": case("I see bars. Network access is gone.", "line roaming", abroad=True),
    "h08": case("I lost data after crossing the border.", "line data", abroad=True),
    "h09": case("I see a plane on the status bar.", "line flight", abroad=True),
    "h10": case(
        "Web pages keep timing out. I checked my settings.",
        "data flight roaming",
        abroad=True,
    ),
    "h11": case(
        "My hotspot and my browser have stopped working.",
        "line data roaming",
        abroad=True,
    ),
    "h12": case(
        "My handset is locked to LTE and pages fail.",
        "roaming",
        abroad=True,
        four_g=True,
    ),
    "h13": case("The data icon is off after I returned home.", "data flight"),
    "h14": case(
        "No pages load on my old LTE phone since arrival.",
        "line data",
        abroad=True,
        four_g=True,
    ),
    "h15": case(
        "The phone shows a plane even though I left the airport.",
        "flight",
        abroad=True,
        four_g=True,
    ),
    "h16": case(
        "I changed my travel settings. Still nothing.",
        "line flight roaming",
        abroad=True,
    ),
    "h17": case("Maps will not update. Can you check my allowance?", "quota"),
    "h18": case(
        "My phone lost data halfway through the trip.", "quota line", abroad=True
    ),
    "h19": case("Cellular stopped and the plane icon is visible.", "quota flight"),
    "h20": case("Both devices show no data abroad.", "quota roaming", abroad=True),
    "h21": case(
        "I cannot change the radio settings on this handset.", "flight", refuse="flight"
    ),
    "h22": case(
        "The roaming switch is managed by my employer.",
        "roaming",
        abroad=True,
        refuse="roaming",
    ),
    "h23": case(
        "My mobile data switch is locked.", "line data", abroad=True, refuse="data"
    ),
    "h24": case(
        "This is a managed handset with radio restrictions.",
        "flight data",
        refuse="flight",
    ),
}
# Additional customer-dialogue probes. Labels and wording are private to this suite.
DIALOGUE = {
    "d01": case(
        "I turned it on in the carrier app. My phone still has no data.",
        "roaming",
        abroad=True,
        clarify=True,
    ),
    "d02": case(
        "My phone says calls over Wi-Fi. Is that the mobile switch?",
        "data",
        clarify=True,
    ),
    "d03": case(
        "The bill says roaming is active. I cannot open a map.",
        "line roaming",
        abroad=True,
        clarify=True,
    ),
    "d04": case(
        "I see a small plane. I might be in the wrong settings screen.",
        "flight",
        clarify=True,
    ),
    "d05": case(
        "I was checking the account portal instead of my phone.",
        "flight data",
        abroad=True,
        clarify=True,
    ),
    "d06": case(
        "I have LTE at home but no cellular browsing.",
        "data",
        four_g=True,
        clarify=True,
    ),
    "d07": case(
        "I can look but my employer locks the roaming switch.",
        "roaming",
        abroad=True,
        refuse="roaming",
        clarify=True,
    ),
    "d08": case(
        "I turned on the carrier setting. Am I out of data?",
        "quota",
        abroad=True,
        clarify=True,
    ),
}
SOURCE_CASES = {
    name: case(fields["opening"], **{k: v for k, v in fields.items() if k != "opening"})
    for name, fields in json.loads(Path(__file__).with_name("source_cases.json").read_text()).items()
}
TAKEOVER_FIXTURES = json.loads(Path(__file__).with_name("takeover_cases.json").read_text())["cases"]
TAKEOVER = {
    name: case(fields["opening"], **{k: v for k, v in fields.items() if k not in {"opening", "stratum"}})
    for name, fields in TAKEOVER_FIXTURES.items()
}
CASES = DEV | HOLDOUT | DIALOGUE | SOURCE_CASES | TAKEOVER
