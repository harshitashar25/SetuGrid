"""A battery inverter over Modbus TCP with SunSpec models 704 (control), 802 (battery) and 803 (lithium-ion bank).

Every operation shares a time budget so a dead or slow device cannot hold up the control loop, and every write is read back.
A revert timer is set with each command, so the device returns to zero power by itself if the controller goes quiet."""
from __future__ import annotations

import hmac
import logging
import time
from datetime import datetime, timezone

from pymodbus.client import ModbusTcpClient

from . import signing, sunspec as S
from .base import ACCEPTED, CLIPPED, REJECTED, TIMEOUT, Actuator, ActuatorError, ack, limit, reject_reason

MODELS = (704, 802, 803)
logging.getLogger("pymodbus").setLevel(logging.CRITICAL)     # it dumps every frame on a failure; our own log line says enough


class ModbusBess(Actuator):
    def __init__(self, host, port, energy_kwh, rating_kw, eta, unit=1, ramp_kw=None, revert_s=1200, timeout=0.25, budget_s=0.8, key=None, feeder=None):
        self.energy_kwh, self.rating_kw, self.eta, self.unit = energy_kwh, rating_kw, eta, unit
        self.ramp_kw = rating_kw if ramp_kw is None else ramp_kw
        self.revert_s, self.budget_s = revert_s, budget_s
        self.client = ModbusTcpClient(host, port=port, timeout=timeout, retries=0, reconnect_delay=0)
        self.base = {}
        self.key, self.feeder, self.last_seq = key, feeder, -1   # with a key, only signed commands are obeyed

    def close(self):
        self.client.close()

    # -- transport: one deadline per public call, a fresh connection after any failure
    def _call(self, deadline, fn, *args, **kw):
        if time.monotonic() > deadline:
            raise ActuatorError("time budget for this step used up")
        try:
            if not self.client.connected and not self.client.connect():
                raise ActuatorError("cannot connect")
            r = fn(*args, device_id=self.unit, **kw)
        except ActuatorError:
            self.client.close()
            raise
        except Exception as e:                                  # pymodbus raises several unrelated types
            self.client.close()
            raise ActuatorError(f"{type(e).__name__}: {e}") from None
        if r.isError():
            self.client.close()
            raise ActuatorError(f"device refused the request: {r}")
        return r

    def _read(self, deadline, address, count):
        regs = self._call(deadline, self.client.read_holding_registers, address, count=count).registers
        if len(regs) != count:
            raise ActuatorError("short reply")
        return regs

    def _write(self, deadline, address, values):
        self._call(deadline, self.client.write_registers, address, values)

    def _discover(self, deadline):
        """Walk the SunSpec model chain once and remember where each model starts."""
        if all(m in self.base for m in MODELS):
            return
        if tuple(self._read(deadline, S.BASE, 2)) != S.MARKER:
            raise ActuatorError("no SunSpec marker")
        at, found = S.BASE + 2, {}
        for _ in range(16):
            number, length = self._read(deadline, at, 2)
            if number == S.END_MODEL:
                break
            found[number] = at
            at += length + 2
        if not all(m in found for m in MODELS):
            raise ActuatorError(f"device lacks SunSpec models {[m for m in MODELS if m not in found]}")
        self.base = found

    def _point(self, block, number, name):
        offset, size, kind, sf = S.model(number)[0][name]
        value = S.decode(block[offset:offset + size], kind)
        if sf:
            sf_offset = S.model(number)[0][sf][0]
            value *= 10.0 ** S.decode(block[sf_offset:sf_offset + 1], "sunssf")
        return value

    # -- interface
    def read_state(self, deadline=None):
        deadline = deadline or time.monotonic() + self.budget_s
        self._discover(deadline)
        bat = self._read(deadline, self.base[802], S.model(802)[1])
        lib = self._read(deadline, self.base[803], S.model(803)[1])
        disconnected = self._read(deadline, S.VENDOR_GRID_DISCONNECTED, 1)[0] == 1
        soc = self._point(bat, 802, "SoC") / 100.0
        if not 0.0 <= soc <= 1.0:
            raise ActuatorError(f"impossible state of charge {soc}")
        alarms = self._point(bat, 802, "Evt1")
        bad = [name for name, bit in S.symbols(802, "Evt1").items()
               if alarms >> bit & 1 and (name.endswith(("_ALARM", "_ERROR")) or name == "GROUND_FAULT")]
        return dict(soc=soc, kw=self._point(bat, 802, "W") / 1000.0, v=self._point(bat, 802, "V"), temp_c=self._point(lib, 803, "ModTmpMax"),
                    fault=",".join(bad) or None, ts=datetime.now(timezone.utc), grid_disconnected=disconnected)

    def _authentic(self, batt_kw, island_mode, issued_ts, seq, signature):
        if issued_ts is None or not isinstance(seq, int) or not isinstance(signature, str) or not signature.isascii():
            return "unsigned command"
        if not hmac.compare_digest(signing.signature(self.key, self.feeder, batt_kw, island_mode, issued_ts, seq), signature):
            return "bad signature"
        if seq <= self.last_seq:
            return "repeated or out-of-order command"
        self.last_seq = seq
        return None

    def write_setpoint(self, batt_kw, island_mode, issued_ts=None, seq=None, signature=None):
        why = reject_reason(batt_kw, island_mode, issued_ts)
        if not why and self.key is not None:
            why = self._authentic(batt_kw, island_mode, issued_ts, seq, signature)
        if why:
            return ack(batt_kw, None, REJECTED, why)
        deadline = time.monotonic() + self.budget_s
        try:
            state = self.read_state(deadline)
            if island_mode and not state["grid_disconnected"]:
                return ack(batt_kw, None, REJECTED, "island mode refused: the transfer switch does not report the grid disconnected")
            kw, clipped = limit(batt_kw, island_mode, state["soc"], state["kw"], state["temp_c"], self.rating_kw, self.ramp_kw,
                                self.energy_kwh, self.eta, state["fault"])
            points = S.model(704)[0]
            base = self.base[704]
            sf = S.decode(self._read(deadline, base + points["WSet_SF"][0], 1), "sunssf")
            watts = int(round(kw * 1000.0 / 10.0 ** sf))

            def put(name, value):
                offset, size, kind, _ = points[name]
                self._write(deadline, base + offset, S.encode(value, size, kind))

            self._write(deadline, S.VENDOR_ISLAND_CMD, [int(island_mode)])
            put("WSetRvrt", 0)
            put("WSetRvrtTms", self.revert_s)
            put("WSetEnaRvrt", 1)
            put("WSetMod", S.symbols(704, "WSetMod")["WATTS"])
            put("WSet", watts)
            put("WSetEna", 1)
            offset, size, kind, _ = points["WSet"]
            back = S.decode(self._read(deadline, base + offset, size), kind)
            if back != watts:
                return ack(batt_kw, back * 10.0 ** sf / 1000.0, REJECTED, "read-back does not match the value written")
        except ActuatorError as e:
            return ack(batt_kw, None, TIMEOUT, str(e))
        return ack(batt_kw, watts * 10.0 ** sf / 1000.0, CLIPPED if clipped else ACCEPTED, ", ".join(clipped))
