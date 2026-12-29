"""A pretend SunSpec battery inverter on Modbus TCP, for tests and demonstrations. It is not a model of any product.

It simulates charge limits, a ramp limit, temperature derating, alarms, slow replies and dropped connections, and it keeps its own
record of every command that breached a limit, so tests can check the adapter from the far side of the wire.

    python -m live.adapters.mock_inverter --port 5020 --kwh 30 --follow RN-1    # --follow takes the grid state from the simulated meter
"""
from __future__ import annotations

import argparse
import asyncio
import json
import threading
import time

from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import DataType, SimData, SimDevice

from . import sunspec as S
from .base import SOC_MAX, SOC_MIN, STEP_H, TOL_KW, power_limit

SF = dict(WHRtg_SF=1, SoC_SF=-1, V_SF=-1, W_SF=1, WSet_SF=0, ModTmp_SF=-1)
MODELS = (1, 704, 802, 803)


class MockInverter:
    def __init__(self, host="127.0.0.1", port=5020, kwh=30.0, rating_kw=15.0, ramp_kw=None, eta=0.95, soc=0.9):
        self.host, self.port, self.kwh, self.rating_kw, self.eta = host, port, kwh, rating_kw, eta
        self.ramp_kw = rating_kw if ramp_kw is None else ramp_kw
        self.soc, self.kw, self.temp_c, self.alarms = soc, 0.0, 30.0, 0
        self.grid_disconnected = False
        self.delay_s = 0.0
        self.breaches, self.commands = [], []
        self.image, self.at = [0] * (S.VENDOR_BASE - S.BASE + S.VENDOR_LEN), {}
        self._build_image()
        self._thread = self._loop = self._server = None
        self._reverts_at = None

    # -- register image
    def _build_image(self):
        self.image[0:2] = S.MARKER
        at = 2
        for number in MODELS:
            length = S.model(number)[1]
            self.at[number] = at
            self.image[at:at + 2] = [number, length - 2]
            at += length
        self.image[at:at + 2] = [S.END_MODEL, 0]
        self.length = at + 2
        for number in (704, 802, 803):
            for name, value in SF.items():
                if name in S.model(number)[0]:
                    self._set(number, name, value)
        self._set(704, "WSet", 0)
        self._set(802, "WHRtg", round(self.kwh * 1000 / 10 ** SF["WHRtg_SF"]))
        self._refresh()

    def _set(self, number, name, value):
        offset, size, kind, _ = S.model(number)[0][name]
        start = self.at[number] + offset
        self.image[start:start + size] = S.encode(value, size, kind)

    def _get(self, number, name):
        offset, size, kind, _ = S.model(number)[0][name]
        start = self.at[number] + offset
        return S.decode(self.image[start:start + size], kind)

    def _refresh(self):
        self._set(802, "SoC", round(self.soc * 100 / 10 ** SF["SoC_SF"]))
        self._set(802, "W", round(self.kw * 1000 / 10 ** SF["W_SF"]))
        self._set(802, "V", round(400.0 / 10 ** SF["V_SF"]))
        self._set(802, "Evt1", self.alarms)
        self._set(803, "ModTmpMax", round(self.temp_c / 10 ** SF["ModTmp_SF"]))
        self.image[S.VENDOR_GRID_DISCONNECTED - S.BASE] = int(self.grid_disconnected)

    # -- behaviour
    def _command(self, watts):
        """A new power setpoint: judge it, then act on it for one control step."""
        kw = watts * 10 ** SF["WSet_SF"] / 1000.0
        island = bool(self.image[S.VENDOR_ISLAND_CMD - S.BASE])
        cap = power_limit(self.rating_kw, self.temp_c)
        breach = []
        if abs(kw) > cap + TOL_KW:
            breach.append("power")
        if not island and abs(kw - self.kw) > self.ramp_kw + TOL_KW and abs(kw) > TOL_KW and abs(abs(kw) - cap) > TOL_KW:
            breach.append("ramp")
        if (kw > TOL_KW and self.soc <= SOC_MIN - 0.001) or (kw < -TOL_KW and self.soc >= SOC_MAX + 0.001):
            breach.append("state of charge")
        if island and not self.grid_disconnected:
            breach.append("island while the grid is connected")
        if breach:
            self.breaches.append(dict(kw=kw, island=island, what=breach, soc=self.soc))
        self.commands.append(dict(kw=kw, island=island))
        self.kw = min(max(kw, -cap), cap)
        delta = -self.kw * STEP_H / self.eta if self.kw > 0 else -self.kw * STEP_H * self.eta
        self.soc = min(max(self.soc + delta / self.kwh, 0.0), 1.0)

    async def _action(self, function_code, start_address, address, count, registers, values):
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self._reverts_at and time.monotonic() > self._reverts_at:              # the controller went quiet
            self.kw, self._reverts_at = 0.0, None
            self._set(704, "WSet", self._get(704, "WSetRvrt"))
        offset = address - S.BASE
        if values is not None:
            self.image[offset:offset + count] = values[:count]
            first, size = self.at[704] + S.model(704)[0]["WSet"][0], S.model(704)[0]["WSet"][1]
            if offset == first and count == size:
                self._command(self._get(704, "WSet"))
                self._reverts_at = time.monotonic() + self._get(704, "WSetRvrtTms") if self._get(704, "WSetEnaRvrt") else None
        self._refresh()
        registers[address - start_address:address - start_address + count] = self.image[offset:offset + count]
        return None

    # -- server, in its own thread so tests and the worker can use it from ordinary code
    def start(self):
        ready, failure = threading.Event(), []

        async def serve():
            device = SimDevice(id=1, simdata=[SimData(S.BASE, values=self.image[:self.length], datatype=DataType.REGISTERS),
                                              SimData(S.VENDOR_BASE, values=[0, 0], datatype=DataType.REGISTERS)],
                               action=self._action)
            self._server = ModbusTcpServer(device, address=(self.host, self.port))
            self._loop = asyncio.get_running_loop()
            try:
                await self._server.serve_forever(background=True)
            except Exception as e:                                              # e.g. the port is taken
                failure.append(e)
                ready.set()
                return
            ready.set()
            await self._stopping.wait()
            await self._server.shutdown()

        def run():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._stopping = asyncio.Event()
            loop.run_until_complete(serve())
            loop.close()

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        if not ready.wait(5) or failure:
            raise RuntimeError(f"mock inverter did not start: {failure}")
        return self

    def stop(self):
        """Drop every connection and stop listening; start() brings the same device state back."""
        if self._thread:
            self._loop.call_soon_threadsafe(self._stopping.set)
            self._thread.join(5)
            self._thread = None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=5020)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--kwh", type=float, default=30.0)
    ap.add_argument("--kw", type=float, default=None, help="inverter rating; default 0.5 C")
    ap.add_argument("--follow", help="take the transfer switch state from this feeder's simulated meter stream in Redis")
    a = ap.parse_args()
    dev = MockInverter(a.host, a.port, a.kwh, a.kw or a.kwh / 2).start()
    print(f"mock inverter (SIMULATED) on {a.host}:{a.port}")
    r = None
    if a.follow:
        import redis

        from .. import common, settings
        r = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    seen = 0
    while True:
        time.sleep(0.1)
        if r is not None:
            last = r.xrevrange(common.STREAM.format(dt=a.follow), count=1)
            if last:
                dev.grid_disconnected = not json.loads(last[0][1]["d"])["grid_up"]
        if len(dev.breaches) > seen:
            print("limit breach:", dev.breaches[-1])
            seen = len(dev.breaches)


if __name__ == "__main__":
    main()
