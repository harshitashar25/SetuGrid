"""Password hashing, production start-up checks, the login limiter, command signing, headers and the audit log."""
import os
import unittest
from datetime import datetime, timedelta, timezone

try:
    import redis

    from live import api, audit, auth, passwords, settings
except ImportError:                                          # the live stack's packages are optional
    api = None

try:
    from live.adapters.mock_inverter import MockInverter
    from live.adapters.modbus_bess import ModbusBess
except ImportError:
    MockInverter = None

GOOD = dict(ENV="prod", JWT_SECRET="j" * 32, PW_DISCOM="a-long-operator-password", PW_COMMUNITY="another-long-password")


@unittest.skipIf(api is None, "live dependencies are not installed")
class Passwords(unittest.TestCase):
    def test_hash_has_its_parameters_and_a_fresh_salt(self):
        a, b = passwords.hash_password("s3cret"), passwords.hash_password("s3cret")
        self.assertEqual(a.split("$")[:4], ["scrypt", "16384", "8", "5"])
        self.assertEqual(len(bytes.fromhex(a.split("$")[4])), 16)
        self.assertNotEqual(a, b)
        self.assertNotIn("s3cret", a)
        self.assertTrue(passwords.verify("s3cret", a))
        self.assertFalse(passwords.verify("s3cre", a))
        self.assertFalse(passwords.verify("s3cret", "plain-text"))

    def test_unknown_names_cost_the_same_work(self):
        seen = []

        class Conn:
            def execute(self, *_):
                return self

            def fetchone(self):
                return None

        real = passwords.verify
        passwords.verify = lambda password, stored: seen.append(stored) or real(password, stored)
        try:
            self.assertIsNone(auth.authenticate(Conn(), "nobody", "x"))
        finally:
            passwords.verify = real
        self.assertEqual(seen, [passwords.DUMMY])


@unittest.skipIf(api is None, "live dependencies are not installed")
class Production(unittest.TestCase):
    def test_good_settings_start(self):
        settings.check_production(GOOD)
        settings.check_production({})                        # not prod: the local demo still runs

    def test_each_weak_setting_is_refused(self):
        for name, value in (("JWT_SECRET", None), ("JWT_SECRET", "dev-only-change-me"), ("JWT_SECRET", "j" * 31),
                            ("PW_DISCOM", None), ("PW_DISCOM", "discom-demo"), ("PW_DISCOM", "viewer-demo"),
                            ("PW_COMMUNITY", None), ("PW_COMMUNITY", "community-demo")):
            env = dict(GOOD)
            env.pop(name) if value is None else env.__setitem__(name, value)
            with self.subTest(name=name, value=value), self.assertRaises(SystemExit) as stop:
                settings.check_production(env)
            self.assertIn(name, str(stop.exception))

    def test_modbus_needs_its_own_key(self):
        for key in (None, "short", GOOD["JWT_SECRET"]):
            env = dict(GOOD, ACTUATOR="modbus", **({} if key is None else {"ACTUATOR_KEY": key}))
            with self.subTest(key=key), self.assertRaises(SystemExit):
                settings.check_production(env)
        settings.check_production(dict(GOOD, ACTUATOR="modbus", ACTUATOR_KEY="k" * 32))

    def test_production_configs_turn_the_check_on(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.assertIn("{key: ENV, value: prod}", open(os.path.join(root, "render.yaml"), encoding="utf-8").read())
        self.assertIn('ENV = "prod"', open(os.path.join(root, "fly.toml"), encoding="utf-8").read())


@unittest.skipIf(api is None, "live dependencies are not installed")
class Limiter(unittest.TestCase):
    def test_falls_back_to_memory_when_redis_is_down(self):
        dead = redis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2)
        lim = auth.SharedLimiter(dead, most=3, window_s=60)
        with self.assertLogs("uvicorn.error", "WARNING"):
            waits = [lim.attempt("u", "1.2.3.4") for _ in range(4)]
        self.assertEqual(waits[:3], [0, 0, 0])
        self.assertGreater(waits[3], 0)
        self.assertEqual(lim.attempt("u", "5.6.7.8"), 0)      # another address is counted on its own
        lim.clear("u", "1.2.3.4")
        self.assertEqual(lim.attempt("u", "1.2.3.4"), 0)

    @unittest.skipUnless(os.environ.get("SETUSHARE_DB_TESTS") == "1", "requires Redis")
    def test_count_persists_in_redis_and_expires(self):
        client = redis.Redis.from_url(settings.REDIS_URL)
        first, second = auth.SharedLimiter(client, most=3, window_s=60), auth.SharedLimiter(client, most=3, window_s=60)
        first.clear("persist", "a")
        self.assertEqual([first.attempt("persist", "a") for _ in range(3)], [0, 0, 0])
        self.assertGreater(second.attempt("persist", "a"), 0)          # another process sees the same count
        self.assertGreater(client.ttl(first._key("persist", "a")), 0)
        second.clear("persist", "a")
        self.assertEqual(first.attempt("persist", "a"), 0)


@unittest.skipIf(MockInverter is None, "needs requirements-modbus.txt")
class SignedCommands(unittest.TestCase):
    def test_bad_signatures_and_replays_are_refused(self):
        from live.adapters import signing
        from tests.test_modbus_adapter import free_port

        key = b"k" * 32
        dev = MockInverter(port=free_port(), kwh=30, rating_kw=30, soc=0.6).start()
        bess = ModbusBess("127.0.0.1", dev.port, 30, 30, 0.975, key=key, feeder="RN-1")
        try:
            good = signing.command(key, "RN-1", 5.0, False)
            self.assertEqual(bess.write_setpoint(**good)["status"], "accepted")
            self.assertEqual(bess.write_setpoint(**good)["reason"], "repeated or out-of-order command")
            fresh = signing.command(key, "RN-1", 5.0, False)
            stale = datetime.now(timezone.utc) - timedelta(minutes=5)
            for bad in (dict(fresh, batt_kw=25.0), dict(fresh, island_mode=True), dict(fresh, seq=fresh["seq"] + 1), dict(fresh, signature="0" * 64),
                        signing.command(b"x" * 32, "RN-1", 5.0, False), signing.command(key, "RN-2", 5.0, False),
                        dict(batt_kw=5.0, island_mode=False),
                        dict(fresh, issued_ts=stale, signature=signing.signature(key, "RN-1", 5.0, False, stale, fresh["seq"]))):
                with self.subTest(bad=bad):
                    self.assertEqual(bess.write_setpoint(**bad)["status"], "rejected")
            self.assertEqual(len(dev.commands), 1)
        finally:
            bess.close()
            dev.stop()


@unittest.skipUnless(os.environ.get("SETUSHARE_DB_TESTS") == "1" and api is not None, "requires the PostgreSQL app container")
class DatabaseAndHeaders(unittest.TestCase):
    def test_audit_log_cannot_be_changed(self):
        import psycopg

        with psycopg.connect(settings.DATABASE_URL, autocommit=True) as conn:
            audit.record(conn, "tester", "test", "check", dict(a=1))
            for statement in ("update audit_log set action='x'", "delete from audit_log", "truncate audit_log"):
                with self.subTest(statement=statement), self.assertRaises(psycopg.errors.RaiseException):
                    conn.execute(statement)

    def test_login_audit_and_headers_through_the_api(self):
        import psycopg
        from fastapi.testclient import TestClient

        with TestClient(api.app) as client, psycopg.connect(settings.DATABASE_URL, autocommit=True) as conn:
            auth.limiter.clear("discom", "testclient")
            count = lambda: conn.execute("select count(*) from audit_log where action='clock' and username='discom'").fetchone()[0]
            login = client.post("/api/auth/login", json=dict(username="discom", password=os.environ.get("PW_DISCOM", "discom-demo")))
            self.assertEqual(login.status_code, 200)
            token = {"authorization": "Bearer " + login.json()["token"]}
            before = count()
            self.assertEqual(client.post("/api/admin/clock", json=dict(speed=1), headers=token).status_code, 200)
            self.assertEqual(count(), before + 1)
            self.assertNotIn("discom-demo", str(conn.execute("select * from users").fetchall()))
            page = client.get("/console/")
            self.assertEqual((page.headers["x-content-type-options"], page.headers["referrer-policy"]), ("nosniff", "same-origin"))
            self.assertIn("script-src 'self'", page.headers["content-security-policy"])
            self.assertIn("ws://testserver", page.headers["content-security-policy"])
            auth.limiter.clear("nobody", "testclient")
            codes = [client.post("/api/auth/login", json=dict(username="nobody", password="x")).status_code for _ in range(9)]
            self.assertEqual(codes, [401] * 8 + [429])
            auth.limiter.clear("nobody", "testclient")


if __name__ == "__main__":
    unittest.main()
