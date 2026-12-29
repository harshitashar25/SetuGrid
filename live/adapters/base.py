"""The interface between the control loop and the battery equipment.

SIGN CONVENTION, everywhere in this project: battery power in kW is POSITIVE when DISCHARGING (battery supplies the feeder) and
NEGATIVE when CHARGING. SunSpec's model definitions give no direction for 704 WSet or 802 W, so a real device's convention must be
checked against its manual before use.
"""
from __future__ import annotations

import math
from abc import ABC, abstractmethod
from datetime import datetime, timezone

ACCEPTED, CLIPPED, REJECTED, TIMEOUT = "accepted", "clipped", "rejected", "timeout"
DERATE_C, DERATE_FACTOR, STOP_C = 45.0, 0.5, 55.0        # [ASM] above 45 C half power, above 55 C none
SOC_MIN, SOC_MAX = 0.10, 0.95                            # the window the controller's battery guard uses
STEP_H = 0.25
TOL_KW = 0.05
MAX_AGE_S = 60.0                                         # a command older than this is stale


def ack(requested_kw, applied_kw, status, reason=""):
    return dict(requested_kw=requested_kw, applied_kw=applied_kw, status=status, reason=reason)


def power_limit(rating_kw, temp_c):
    return 0.0 if temp_c >= STOP_C else rating_kw * (DERATE_FACTOR if temp_c > DERATE_C else 1.0)


def reject_reason(batt_kw, island_mode, issued_ts=None, now=None):
    """Why a command must not be sent at all, or None."""
    if isinstance(batt_kw, bool) or not isinstance(batt_kw, (int, float)) or not isinstance(island_mode, bool):
        return "malformed command"
    if not math.isfinite(batt_kw):
        return "power is not a finite number"
    if issued_ts is not None:
        if not isinstance(issued_ts, datetime) or issued_ts.tzinfo is None:
            return "malformed timestamp"
        age = ((now or datetime.now(timezone.utc)) - issued_ts).total_seconds()
        if age > MAX_AGE_S or age < -5.0:
            return "stale command"
    return None


def limit(batt_kw, island_mode, soc, now_kw, temp_c, rating_kw, ramp_kw, energy_kwh, eta, fault=None):
    """Clip a finite command to what the equipment may do. Returns (applied_kw, reasons).

    The ramp limit applies only with the grid connected: in island mode the inverter forms the grid and must follow the load."""
    kw, why = float(batt_kw), []

    def clip(lo, hi, reason):
        nonlocal kw
        new = min(max(kw, lo), hi)
        if abs(new - kw) > TOL_KW:
            why.append(reason)
        kw = new

    cap = power_limit(rating_kw, temp_c)
    clip(-cap, cap, "temperature derating" if cap < rating_kw else "power rating")
    room_down = max(soc - SOC_MIN, 0.0) * energy_kwh * eta / STEP_H
    room_up = max(SOC_MAX - soc, 0.0) * energy_kwh / (eta * STEP_H)
    clip(-room_up, room_down, "state of charge window")
    if fault and not island_mode:
        clip(0.0, cap, "device fault: no charging")
    if not island_mode:
        clip(now_kw - ramp_kw, now_kw + ramp_kw, "ramp limit")
        clip(-cap, cap, "temperature derating" if cap < rating_kw else "power rating")   # a derate overrides the ramp
    return kw, why


class ActuatorError(Exception):
    """The equipment could not be read: unreachable, too slow or answering nonsense."""


class Actuator(ABC):
    @abstractmethod
    def read_state(self) -> dict:
        """{soc (0-1), kw (+ discharge), v (V DC), temp_c, fault (str or None), ts}. Raises ActuatorError."""

    @abstractmethod
    def write_setpoint(self, batt_kw, island_mode, issued_ts=None) -> dict:
        """{requested_kw, applied_kw, status: accepted|clipped|rejected|timeout, reason}. Never raises for a bad command."""

    def close(self):
        pass
