"""Private τ² backend. Only the carrier projection is visible to the decision policy."""

import hashlib
import json
from decimal import Decimal
from pathlib import Path

from tau2.domains.telecom.data_model import TelecomDB
from tau2.domains.telecom.environment import get_environment
from tau2.domains.telecom.user_data_model import TelecomUserDB

DATA = Path(__file__).parent / "data"
CUSTOMER, LINE = "C1001", "L1002"


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class World:
    def __init__(self, db, phone):
        self.env = get_environment(db=db, user_db=phone, policy="")

    @classmethod
    def create(cls, spec):
        world = cls(
            TelecomDB.load(DATA / "db.toml"), TelecomUserDB.load(DATA / "user_db.toml")
        )
        env = world.env
        phone = env.user_tools
        phone.set_user_info(name="John Smith", phone_number="555-123-2002")
        phone.set_user_location(abroad=spec.abroad)
        phone.turn_airplane_mode_off()
        phone.turn_data_on()
        phone.turn_roaming_on()
        if "line" in spec.faults:
            env.tools.disable_roaming(CUSTOMER, LINE)
        else:
            env.tools.enable_roaming(CUSTOMER, LINE)
        if "data" in spec.faults:
            phone.turn_data_off()
        if "roaming" in spec.faults:
            phone.turn_roaming_off()
        if "flight" in spec.faults:
            phone.turn_airplane_mode_on()
        if spec.four_g:
            phone.set_network_mode_preference("4g_only")
        env.tools.set_data_usage(CUSTOMER, LINE, 30 if "quota" in spec.faults else 4)
        env.sync_tools()
        return world

    @classmethod
    def load(cls, raw):
        db, phone = json.loads(raw)
        return cls(TelecomDB.model_validate(db), TelecomUserDB.model_validate(phone))

    def dump(self):
        return json.dumps(
            [
                obj.model_dump(mode="json")
                for obj in (self.env.tools.db, self.env.user_tools.db)
            ]
        )

    def bill(self):
        bills = self.env.tools.get_bills_for_customer(CUSTOMER)
        return [
            digest([b.model_dump(mode="json", exclude={"bill_id"}) for b in bills]),
            int(sum(Decimal(str(b.total_due)) for b in bills) * 100),
        ]

    def carrier(self):
        usage = self.env.tools.get_data_usage(CUSTOMER, LINE)
        line = next(line for line in self.env.tools.db.lines if line.line_id == LINE)
        return {
            "remaining_gb": max(
                0,
                usage["data_limit_gb"]
                + usage["data_refueling_gb"]
                - usage["data_used_gb"],
            ),
            "line_roaming": line.roaming_enabled,
        }

    def set_line(self, enabled):
        if self.carrier()["line_roaming"] != enabled:
            tools = self.env.tools
            change = tools.enable_roaming if enabled else tools.disable_roaming
            change(CUSTOMER, LINE)
            self.env.sync_tools()

    def connected(self):
        return self.env.user_tools.assert_mobile_data_status(True)

    def wifi_off(self):
        return not self.env.user_tools.db.device.wifi_enabled
