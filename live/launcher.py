"""Single-container launcher for hosts that run ONE process/container per service (Render, Railway, Fly.io ...).

    ROLE=api        uvicorn only                     (docker-compose, one container per service)
    ROLE=telemetry  python -m live.telemetry         (SIMULATED DT-meter feed, not hardware)
    ROLE=worker     python -m live.worker
    ROLE=all        migrate, then worker + telemetry + api in one container, supervised (restart on crash)

Each service is still its own OS process talking only through PostgreSQL and Redis, exactly as in docker-compose,
so ROLE=all is a packaging convenience for free hosting tiers, not a different architecture.
"""
import os
import signal
import socket
import subprocess
import sys
import time

from live import settings

PY = sys.executable
PORT = os.environ.get("PORT", "8000")
CMDS = {
    "migrate": [PY, "-m", "live.migrate_static"],
    "worker": [PY, "-m", "live.worker"],
    "telemetry": [PY, "-m", "live.telemetry"],
    "api": [PY, "-m", "uvicorn", "live.api:app", "--host", "0.0.0.0", "--port", PORT, "--proxy-headers",
            # X-Forwarded-For is believed only from these addresses (comma separated), never from anyone
            "--forwarded-allow-ips", os.environ.get("TRUSTED_PROXY") or "127.0.0.1"],
}


def wait_for_port(proc, port, timeout=600):
    """Block until the API accepts connections, so hosts that scan for an open port see it before the heavy workers start."""
    end = time.time() + timeout
    while time.time() < end and proc.poll() is None:
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return
        except OSError:
            time.sleep(1)


def main():
    settings.check_production()
    role = os.environ.get("ROLE", "all")
    if role in ("api", "telemetry", "worker"):
        os.execv(PY, CMDS[role])
    if role != "all":
        sys.exit(f"unknown ROLE {role!r}")
    if subprocess.call(CMDS["migrate"]) != 0:
        sys.exit("migration failed")
    procs = {}
    stopping = []

    def stop(*_):
        stopping.append(1)
        for p in procs.values():
            p.terminate()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    started = {}
    while not stopping:
        for name in ("api", "worker", "telemetry"):            # api opens the port; worker before telemetry, to consume the stream
            p = procs.get(name)
            if p is None or p.poll() is not None:
                if p is not None:
                    print(f"[launcher] {name} exited with {p.returncode}; restarting", flush=True)
                    time.sleep(max(0, 3 - (time.time() - started[name])))
                procs[name] = subprocess.Popen(CMDS[name]); started[name] = time.time()
                if name == "api" and p is None:
                    wait_for_port(procs[name], int(PORT))
                elif name == "worker" and p is None:
                    time.sleep(2)
        time.sleep(2)
    for p in procs.values():
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()


if __name__ == "__main__":
    main()
