"""The Modbus adapter against the mock inverter, over real TCP on a free port."""
import math
import os
import socket
import time
import unittest
from datetime import datetime, timedelta, timezone

from setugrid.config import BatterySpec

try:
    from live.adapters.mock_inverter import MockInverter
    from live.adapters.modbus_bess import ModbusBess
    from live.adapters.base import ActuatorError
except ImportError:                                          # pymodbus and pysunspec2 are optional
    MockInverter = None

BAT = BatterySpec(30)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipIf(MockInverter is None, "needs requirements-modbus.txt")
class Adapter(unittest.TestCase):
    def setUp(self):
        self.dev = MockInverter(port=free_port(), kwh=30, rating_kw=30, ramp_kw=30, eta=BAT.eta_one_way, soc=0.6).start()
        self.bess = ModbusBess("127.0.0.1", self.dev.port, 30, 30, BAT.eta_one_way, ramp_kw=30)

    def tearDown(self):
        self.bess.close()
        self.dev.stop()

    def test_reads_state_with_the_official_scale_factors(self):
        state = self.bess.read_state()
        self.assertAlmostEqual(state["soc"], 0.6, places=3)
        self.assertEqual((state["kw"], state["temp_c"], state["fault"], state["v"]), (0.0, 30.0, None, 400.0))

    def test_valid_command_is_accepted_and_positive_means_discharge(self):
        out = self.bess.write_setpoint(12.5, False)
        self.assertEqual((out["status"], out["applied_kw"]), ("accepted", 12.5))
        self.assertLess(self.dev.soc, 0.6)
        self.assertEqual(self.bess.write_setpoint(-10.0, False)["status"], "accepted")
        self.assertEqual(self.dev.kw, -10.0)
        self.assertEqual(self.dev.breaches, [])

    def test_over_power_ramp_and_temperature_are_clipped(self):
        out = self.bess.write_setpoint(500.0, False)
        self.assertEqual((out["status"], out["applied_kw"]), ("clipped", 30.0))
        out = self.bess.write_setpoint(-30.0, False)                 # a full reversal exceeds the ramp limit
        self.assertEqual((out["status"], out["applied_kw"]), ("clipped", 0.0))
        self.assertIn("ramp", out["reason"])
        self.dev.temp_c = 50.0
        out = self.bess.write_setpoint(30.0, False)
        self.assertEqual((out["status"], out["applied_kw"]), ("clipped", 15.0))
        self.assertEqual(self.dev.breaches, [])

    def test_charge_window_is_enforced(self):
        self.dev.soc = 0.949
        out = self.bess.write_setpoint(-30.0, False)
        self.assertEqual(out["status"], "clipped")
        self.assertLess(abs(out["applied_kw"]), 0.2)
        self.assertEqual(self.dev.breaches, [])

    def test_invalid_commands_never_reach_the_device(self):
        old = datetime.now(timezone.utc) - timedelta(minutes=5)
        for args in ((math.nan, False), (math.inf, False), ("10", False), (True, False), (1.0, "yes"), (1.0, False, old), (1.0, False, "now")):
            with self.subTest(args=args):
                self.assertEqual(self.bess.write_setpoint(*args)["status"], "rejected")
        self.assertEqual(self.dev.commands, [])

    def test_island_mode_needs_the_transfer_switch(self):
        out = self.bess.write_setpoint(5.0, True)
        self.assertEqual(out["status"], "rejected")
        self.assertEqual(self.dev.commands, [])
        self.dev.grid_disconnected = True
        self.assertEqual(self.bess.write_setpoint(20.0, True)["status"], "accepted")
        self.assertEqual(self.dev.breaches, [])

    def test_alarm_is_reported_and_stops_charging(self):
        self.dev.alarms = 1 << 1                                     # OVER_TEMP_ALARM in model 802
        self.assertEqual(self.bess.read_state()["fault"], "OVER_TEMP_ALARM")
        self.assertEqual(self.bess.write_setpoint(-10.0, False)["applied_kw"], 0.0)
        self.dev.alarms = 1 << 2                                     # a warning is not a fault
        self.assertIsNone(self.bess.read_state()["fault"])

    def test_slow_device_times_out_within_the_step(self):
        self.dev.delay_s = 1.0
        t0 = time.monotonic()
        self.assertEqual(self.bess.write_setpoint(5.0, False)["status"], "timeout")
        self.assertLess(time.monotonic() - t0, 1.0)                  # the fastest worker tick

    def test_dropped_connection_then_recovery(self):
        self.assertEqual(self.bess.write_setpoint(5.0, False)["status"], "accepted")
        self.dev.stop()
        with self.assertRaises(ActuatorError):
            self.bess.read_state()
        self.assertEqual(self.bess.write_setpoint(5.0, False)["status"], "timeout")
        self.dev.start()
        time.sleep(0.2)
        self.assertEqual(self.bess.write_setpoint(5.0, False)["status"], "accepted")
        self.assertEqual(self.dev.breaches, [])

    def test_revert_timer_returns_to_zero_power(self):
        self.bess.revert_s = 1
        self.bess.write_setpoint(10.0, False)
        self.assertEqual(self.bess.read_state()["kw"], 10.0)
        time.sleep(1.3)
        self.assertEqual(self.bess.read_state()["kw"], 0.0)

    def test_the_mock_does_notice_a_breach(self):
        """So that 'no breaches' above means something."""
        self.dev._command(99_000)
        self.assertIn("power", self.dev.breaches[0]["what"])


class SimAdapterAndFallback(unittest.TestCase):
    def _run(self, observe_extra):
        from setugrid import demo, sim
        from setugrid.config import SCENARIOS, RN1

        kn = sim.make_knowledge(SCENARIOS["S2"], 9100, RN1)
        data = demo.demo_data("S2", 7, RN1, None)

        def observe(g):
            d, s = divmod(g, 96)
            if d < demo.N_WARM:
                return None
            return dict(loads={c: float(data[c][d][s]) for c in ("crit", "ess", "comf", "flex")}, pv=float(data["pv"][d][s]),
                        up=True, tamb=float(data["tamb"][d][s]), **observe_extra(s))

        steps = sim.simulate_iter(data, demo.N_WARM, 1, dict(kind="SG", battery_kwh=30), kn, seed=7, feeder=RN1, observe=observe)
        return [s for s in steps if s["live"]]

    def test_sim_adapter_follows_the_controller_exactly(self):
        from live.adapters.sim import SimActuator

        steps = self._run(lambda s: {})
        act = SimActuator(steps[0]["soc"], BAT)
        for step in steps[1:]:
            act.write_setpoint(step["executed_batt_kw"], False)
        self.assertAlmostEqual(act.soc_kwh, steps[-1]["soc"], places=6)

    def test_equipment_fault_uses_the_safe_rung_and_recovers(self):
        steps = self._run(lambda s: dict(actuator_fault="unreachable") if 40 <= s < 44 else {})
        self.assertEqual([s["source"] for s in steps[40:44]], ["safe"] * 4)
        self.assertTrue(steps[40]["fallback"].startswith("actuator:"))
        self.assertEqual(steps[44]["source"], "optimiser")

    def test_measured_charge_replaces_the_modelled_one(self):
        steps = self._run(lambda s: dict(soc_kwh=12.0) if s == 50 else {})
        self.assertAlmostEqual(steps[50]["soc"], 12.0 - (steps[50]["executed_batt_kw"] * 0.25
                               / (BAT.eta_one_way if steps[50]["executed_batt_kw"] > 0 else 1 / BAT.eta_one_way)), places=5)

    def test_load_limit_and_shed_request_apply_while_the_grid_is_up(self):
        free = self._run(lambda s: {})
        limit = self._run(lambda s: dict(limit_kw=30.0) if 76 <= s < 80 else {})
        shed = self._run(lambda s: dict(shed_lanes=2) if 76 <= s < 80 else {})
        for k in range(76, 80):
            self.assertLessEqual(limit[k]["grid_kw"], 30.0 + 1e-6 if sum(limit[k]["shed"]) < 4 else free[k]["grid_kw"])
            self.assertLess(limit[k]["grid_kw"], free[k]["grid_kw"])
            self.assertGreaterEqual(sum(shed[k]["shed"]), 2)
            self.assertEqual(shed[k]["crit_unserved_kw"], 0.0)


def scratch_database(test):
    """A database of the test's own, dropped afterwards: this test writes ledger rows, which are append-only and would
    stop the worker of whatever database the other tests use."""
    import psycopg
    from psycopg.conninfo import make_conninfo

    from live import db, settings

    name = f"setugrid_modbus_test_{os.getpid()}"
    with psycopg.connect(settings.DATABASE_URL, autocommit=True) as admin:
        admin.execute(f"create database {name}")
    url = make_conninfo(settings.DATABASE_URL, dbname=name)

    def drop():
        with psycopg.connect(settings.DATABASE_URL, autocommit=True) as admin:
            admin.execute(f"drop database {name} with (force)")

    test.addCleanup(drop)
    with psycopg.connect(url, autocommit=True) as conn, psycopg.connect(settings.DATABASE_URL) as source:
        db.apply_schema(conn)
        columns = "dt_id,name,kva,n_households,n_shops,pv_kwp,scenario,battery_kwh,blurb,feeder,config"
        for row in source.execute(f"select {columns} from dts where dt_id='RN-1'").fetchall():
            conn.execute(f"insert into dts({columns}) values ({','.join(['%s'] * len(row))})",
                         [db.J(v) if isinstance(v, (dict, list)) else v for v in row])
    return url


@unittest.skipUnless(os.environ.get("SETUSHARE_DB_TESTS") == "1" and MockInverter is not None,
                     "requires the PostgreSQL app container and requirements-modbus.txt")
class WorkerDay(unittest.TestCase):
    def test_a_full_simulated_day_through_modbus_with_an_outage_of_the_link(self):
        import psycopg

        from live import common, db, events, settings, worker
        from setugrid import sim
        from setugrid.config import SCENARIOS

        dev = MockInverter(port=free_port(), kwh=30, rating_kw=30, eta=BAT.eta_one_way, soc=0.9).start()
        old = settings.ACTUATOR, settings.MODBUS_PORT, settings.MODBUS_DT
        settings.ACTUATOR, settings.MODBUS_PORT, settings.MODBUS_DT = "modbus", dev.port, "RN-1"
        url = scratch_database(self)
        origin = settings.BATCH_DEMO_DAY + timedelta(days=400)
        try:
            with psycopg.connect(url, autocommit=True) as conn:
                new = events.DemandEvent(event_id="test-limit", start=origin + timedelta(hours=8), duration_min=60, load_limit_kw=25)
                self.assertTrue(events.store(conn, "RN-1", new, "test"))
                self.assertFalse(events.store(conn, "RN-1", new, "test"))       # the same ID again is ignored
                dt = common.load_dts(conn)["RN-1"]
                run = worker.DtRunner(dt, sim.make_knowledge(SCENARIOS[dt["scenario"]], 9100, dt["feeder"]))
                data = common.build_epoch_data(dt, 900)
                run.ensure_epoch(conn, self._msg(db, common, dt, data, origin, 0))
                sources = []
                for k in range(96):
                    msg = self._msg(db, common, dt, data, origin, k)
                    dev.grid_disconnected = not msg["grid_up"]
                    if k == 40:
                        dev.stop()
                    if k == 44:
                        dev.start()
                        time.sleep(0.2)
                    sources.append(run.process(conn, msg, publish=False)["30"]["source"])
                run.actuator.close()
                other_sizes_in_safe = conn.execute("select count(*) from battery_state where dt_id='RN-1' and ts >= %s and battery_kwh<>30 and source='safe'",
                                                   (origin,)).fetchone()[0]
                # a restarted worker replays the day from the stored inputs, without touching the device, and matches the ledger
                sent = len(dev.commands)
                again = worker.DtRunner(dt, run.kn)
                again.ensure_epoch(conn, self._msg(db, common, dt, data, origin, 95))     # raises LedgerDiverged if it differs
                again.actuator.close()
                self.assertEqual(len(dev.commands), sent)
                rows = conn.execute("select count(*) filter (where status in ('accepted','clipped')), count(*) filter (where fault like 'unreachable%%'),"
                                    " count(*) filter (where limit_kw is not null) from step_inputs where dt_id='RN-1' and ts >= %s", (origin,)).fetchone()
        finally:
            settings.ACTUATOR, settings.MODBUS_PORT, settings.MODBUS_DT = old
            dev.stop()
        self.assertEqual(sources[40:44], ["safe"] * 4)
        self.assertNotIn("safe", sources[:40] + sources[44:])
        self.assertEqual(other_sizes_in_safe, 0)                       # a fault of the installed battery is its own
        self.assertEqual(rows, (92, 4, 4))
        self.assertEqual(dev.breaches, [])
        self.assertEqual(len(dev.commands), 92)

    @staticmethod
    def _msg(db, common, dt, data, origin, k):
        d, s = divmod(k, 96)
        ts = db.slot_ts(origin, d, s)
        return dict(dt_id="RN-1", epoch=900, day=d, slot=s, ts=ts.isoformat(), origin=origin.isoformat(),
                    clock=f"{s // 4:02d}:{s % 4 * 15:02d}", backfill=False, **common.reading_from_data(dt, data, d, s))


if __name__ == "__main__":
    unittest.main()
