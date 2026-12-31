import os
import unittest
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


@unittest.skipUnless(os.environ.get("SETUSHARE_DB_TESTS") == "1", "requires the PostgreSQL app container")
class SetuSharePostgresApiTests(unittest.TestCase):
    def test_epoch_under_way_keeps_its_solar_setting(self):
        import psycopg

        from live import settings, worker
        from live.db import J

        origin = datetime(2098, 1, 1, tzinfo=settings.IST)
        with psycopg.connect(settings.DATABASE_URL) as conn:
            def cfg():
                return worker.controller_cfg(conn, "RN-1", 30, origin)
            self.assertEqual(cfg()["island_pv_max_kw"], 9.375)                      # new epoch: current setting
            self.assertEqual(cfg()["island_policy"], "value")
            for executed, expected, ration in (({"batt_kw": 0}, False, False), ({"island_pv_kw": 0.0}, True, False), ({"island_pv_kw": 0.0, "policy": "plan"}, True, True)):
                with conn.transaction(force_rollback=True):
                    conn.execute("insert into mv_ledger(dt_id,battery_kwh,chain,seq,ts,payload,record,prev_hash,hash) "
                                 "values ('RN-1',30,'live',99999999,%s,'{}',%s,'x','y')", (origin, J({"executed": executed})))
                    self.assertEqual("island_pv" in cfg(), expected)
                    self.assertEqual("island_policy" in cfg(), ration)              # and the rationing rule it started with

    def test_bundle_day_start_carries_the_indian_calendar_date(self):
        """The console reads the date from the first ten characters, so a UTC timestamp would show the day before."""
        import psycopg

        from live import bundle, settings

        with psycopg.connect(settings.DATABASE_URL) as conn:
            conn.execute("set time zone 'UTC'")
            start = bundle.day_bundle(conn, "RN-1")["day_start"]
        self.assertEqual(start[10:], "T00:00:00+05:30")

    def test_settlement_is_idempotent_period_unique_and_append_only(self):
        import psycopg
        from fastapi import HTTPException

        from live import api, settings

        class FixtureRollback(Exception):
            pass

        class SingleConnectionPool:
            def __init__(self, conn):
                self.conn = conn

            @contextmanager
            def connection(self):
                yield self.conn

        source_day = date(2099, 12, 1)
        target_day = source_day + timedelta(days=1)
        household_id = "hh-setushare-integration"
        user = {"sub": "community", "role": "community_operator", "dts": ["RN-1"]}
        community_value = api.ShareSettlementRequest(
            settlement_period=source_day,
            idempotency_key="integration-settle-2099-12-01",
            evidence=[],
        )

        with psycopg.connect(settings.DATABASE_URL) as conn:
            api.app.state.pool = SingleConnectionPool(conn)
            try:
                with conn.transaction():
                    conn.execute(
                        "insert into share_households(dt_id,household_id,archetype,cohort,need_score,need_weight,profile_seed,holdout,is_synthetic) "
                        "values ('RN-1',%s,'standard_need','standard_need',0.5,1.125,12345,false,true)",
                        (household_id,),
                    )
                    for target in (source_day, target_day):
                        conn.execute(
                            "insert into share_entitlement_days(dt_id,target_day,household_count,available_budget_kwh,essential_allocated_kwh,"
                            "comfort_allocated_kwh,unallocated_budget_kwh,assumptions,calculation_version,is_synthetic) "
                            "values ('RN-1',%s,1,10,2,2,6,'{}','integration-v1',true)",
                            (target,),
                        )
                        conn.execute(
                            "insert into share_entitlements(dt_id,target_day,household_id,essential_floor_kwh,essential_kwh,comfort_kwh,calculation_version,is_synthetic) "
                            "values ('RN-1',%s,%s,1,2,2,'integration-v1',true)",
                            (target, household_id),
                        )
                    conn.execute(
                        "insert into share_release_days(dt_id,source_day,target_day,eligible_gap_kwh,released_kwh,routed_kwh,unrouted_kwh,"
                        "physical_supply_added_kwh,calculation_version,is_synthetic) values ('RN-1',%s,%s,2,2,2,0,0,'integration-v1',true)",
                        (source_day, target_day),
                    )
                    conn.execute(
                        "insert into share_released_energy(dt_id,source_day,target_day,household_id,released_kwh,routed_kwh,calculation_version,is_synthetic) "
                        "values ('RN-1',%s,%s,%s,2,2,'integration-v1',true)",
                        (source_day, target_day, household_id),
                    )
                    price_at = datetime.combine(target_day, time(18, 0), tzinfo=ZoneInfo("Asia/Kolkata"))
                    conn.execute(
                        "insert into share_price_intervals(dt_id,battery_kwh,ts,shadow_price_rs_per_kwh,status,source,is_authoritative,is_synthetic) "
                        "values ('RN-1',30,%s,2,'valid','optimiser',true,true)",
                        (price_at,),
                    )

                    first = api.settle_share("RN-1", community_value, user)
                    replay = api.settle_share("RN-1", community_value, user)
                    self.assertEqual(first, replay)
                    self.assertEqual(first["credits_total_rs"], 2.0)
                    self.assertAlmostEqual(first["allocations"]["hybrid_nash_shapley"]["distributed_value_rs"], 30.0, places=6)
                    self.assertEqual(first["allocations"]["virtual_net_metering"]["unallocated_value_rs"], 0.0)
                    with self.assertRaises(HTTPException) as period_conflict:
                        api.settle_share(
                            "RN-1",
                            api.ShareSettlementRequest(settlement_period=source_day, idempotency_key="different-key-2099", evidence=[]),
                            user,
                        )
                    self.assertEqual(period_conflict.exception.status_code, 409)
                    with self.assertRaises(HTTPException) as payload_conflict:
                        api.settle_share(
                            "RN-1",
                            api.ShareSettlementRequest(
                                settlement_period=source_day,
                                idempotency_key=community_value.idempotency_key,
                                evidence=[api.ShareEvidence(household_id=household_id, evidence_tier="E2")],
                            ),
                            user,
                        )
                    self.assertEqual(payload_conflict.exception.status_code, 409)

                    read = api.entitlements("RN-1", source_day, user)
                    self.assertEqual(read["settlement"]["credits_total_rs"], 2.0)
                    self.assertEqual(read["households"][0]["evidence_tier"], "E0")
                    self.assertEqual(read["release"]["physical_supply_added_kwh"], 0.0)
                    journal_count = conn.execute(
                        "select count(*) from share_credit_journal where dt_id='RN-1' and household_id=%s", (household_id,)
                    ).fetchone()[0]
                    settlement_count = conn.execute(
                        "select count(*) from share_settlements where dt_id='RN-1' and settlement_period=%s", (source_day,)
                    ).fetchone()[0]
                    self.assertEqual(journal_count, 1)
                    self.assertEqual(settlement_count, 1)

                    with self.assertRaises(psycopg.errors.RaiseException):
                        with conn.transaction():
                            conn.execute(
                                "update share_credit_journal set credit_rs=0 where dt_id='RN-1' and household_id=%s",
                                (household_id,),
                            )
                    raise FixtureRollback()
            except FixtureRollback:
                pass
        with psycopg.connect(settings.DATABASE_URL) as verification:
            self.assertEqual(
                verification.execute(
                    "select count(*) from share_households where dt_id='RN-1' and household_id=%s", (household_id,)
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                verification.execute(
                    "select count(*) from share_settlements where dt_id='RN-1' and idempotency_key=%s",
                    (community_value.idempotency_key,),
                ).fetchone()[0],
                0,
            )


if __name__ == "__main__":
    unittest.main()