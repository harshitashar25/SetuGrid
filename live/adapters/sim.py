"""The simulated battery behind the same interface as real equipment.

The battery's arithmetic is the controller's own (setugrid.sim.next_soc), so running with ACTUATOR=sim changes nothing."""
from __future__ import annotations

from datetime import datetime, timezone

from setugrid.sim import next_soc

from .base import ACCEPTED, REJECTED, Actuator, ack, reject_reason


class SimActuator(Actuator):
    def __init__(self, soc_kwh, battery, temp_c=25.0):
        self.soc_kwh, self.battery, self.temp_c, self.kw = float(soc_kwh), battery, temp_c, 0.0

    def read_state(self):
        return dict(soc=self.soc_kwh / self.battery.cap_kwh, kw=self.kw, v=None, temp_c=self.temp_c, fault=None, ts=datetime.now(timezone.utc))

    def write_setpoint(self, batt_kw, island_mode, issued_ts=None):
        why = reject_reason(batt_kw, island_mode, issued_ts)
        if why:
            return ack(batt_kw, self.kw, REJECTED, why)
        self.kw = float(batt_kw)
        self.soc_kwh = next_soc(self.soc_kwh, self.kw, self.battery)
        return ack(batt_kw, self.kw, ACCEPTED)
