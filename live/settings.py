"""Runtime configuration for the live services (all from environment variables).

IMPORTANT - what is real and what is simulated
----------------------------------------------
The "DT meter feed" in this application is produced by live/telemetry.py, a SIMULATOR built on the same synthetic
generator as the batch prototype. It stands in for the DT meter / edge gateway that would be installed during the
pilot phase described in the PRD. Nothing here talks to real hardware, a real DT, SCADA, or any DISCOM system.
Likewise the DISCOM "curtailment announcement" signal is simulated.
"""
import os
from datetime import datetime, timedelta, timezone

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://setugrid:setugrid@127.0.0.1:5433/setugrid")
REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")

# Demo clock: one simulated 15-minute step every TICK_SECONDS inside the evening window (17:30-23:30), and every
# OFFPEAK_TICK_SECONDS elsewhere, so a full evening plays out in about two minutes and a whole day in about three.
TICK_SECONDS = float(os.environ.get("TICK_SECONDS", "5"))
OFFPEAK_TICK_SECONDS = float(os.environ.get("OFFPEAK_TICK_SECONDS", "1"))
EPOCH_DAYS = int(os.environ.get("EPOCH_DAYS", "6"))          # simulated days generated per epoch (a restart starts a new epoch)
N_WARM = 20                                                   # warm-up history days used by the forecaster (as in the batch demo)

JWT_SECRET = os.environ.get("JWT_SECRET", "dev-only-change-me")
JWT_TTL_HOURS = int(os.environ.get("JWT_TTL_HOURS", "12"))

IST = timezone(timedelta(hours=5, minutes=30))
SIM_ORIGIN = datetime(2026, 6, 1, 0, 0, tzinfo=IST)            # simulated calendar starts here; the batch demo day is the day before
BATCH_DEMO_DAY = datetime(2026, 5, 31, 0, 0, tzinfo=IST)       # where migrated batch-demo rows are placed (never overlaps live rows)
SLOT_MIN = 15
ACTUATOR = os.environ.get("ACTUATOR", "sim")                  # sim (default) or modbus (SunSpec inverter, see live/adapters)
MODBUS_HOST = os.environ.get("MODBUS_HOST", "127.0.0.1")
MODBUS_PORT = int(os.environ.get("MODBUS_PORT", "5020"))
MODBUS_DT = os.environ.get("MODBUS_DT", "RN-1")               # the one feeder the device serves; the others stay simulated
AUTO_SETTLE = os.environ.get("AUTO_SETTLE", "0") == "1"     # settle each demo feeder's day by itself once its target day has ended

# Solar-assisted islanding: keep a capped share of rooftop solar running during a cut (simulated). ISLAND_PV=0 restores the old behaviour.
ISLAND_PV = os.environ.get("ISLAND_PV", "1") != "0"

# One neighbourhood on the real clock with live weather from the internet (live/live_feed.py). LIVE_WEATHER=0 turns it off.
LIVE_WEATHER = os.environ.get("LIVE_WEATHER", "1") != "0"

# Demo accounts (hard-coded on purpose for this scope; override passwords via env in any shared deployment).
DEMO_USERS = {
    "discom":    dict(password=os.environ.get("PW_DISCOM", "discom-demo"), role="discom_operator", dts="*", name="DISCOM operator (all DTs)"),
    "community": dict(password=os.environ.get("PW_COMMUNITY", "community-demo"), role="community_operator", dts=["RN-1"], name="Community operator (RN-1 only)"),
    "viewer":    dict(password=os.environ.get("PW_VIEWER", "viewer-demo"), role="viewer", dts="*", name="Public demo viewer (read-only)"),
}
