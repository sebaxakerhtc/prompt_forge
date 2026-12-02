"""Shutdown test: graceful Ctrl+C exit with an open SSE connection.

Verifies the exact code path a real Ctrl+C triggers in uvicorn:
``Server.handle_exit`` (the installed SIGINT handler) -> ``should_exit``
-> ``shutdown()`` with ``timeout_graceful_shutdown=3`` -> force-cancel of
the always-open SSE stream task -> clean exit.

Run in-process (no console event delivery needed, which sandbox consoles
do not provide for custom signal handlers).

Usage:  python scripts/test_shutdown.py
"""
import asyncio
import signal
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn  # noqa: E402
from app import app as fastapi_app  # noqa: E402

PORT = 8797
GRACE = 3  # must match timeout_graceful_shutdown in app.py


def open_sse_holder(stop_evt: threading.Event) -> None:
    conn = urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/events", timeout=30)
    print("SSE connected, holding the stream open")
    stop_evt.wait(120)


async def main() -> int:
    config = uvicorn.Config(
        fastapi_app, host="127.0.0.1", port=PORT,
        log_level="warning", timeout_graceful_shutdown=GRACE,
    )
    server = uvicorn.Server(config)
    serve_task = asyncio.create_task(server.serve())

    deadline = time.time() + 20
    while not server.started and time.time() < deadline:
        await asyncio.sleep(0.1)
    if not server.started:
        print("FAIL: server did not start")
        return 1

    stop_evt = threading.Event()
    th = threading.Thread(target=open_sse_holder, args=(stop_evt,), daemon=True)
    th.start()
    await asyncio.sleep(1.0)

    t0 = time.time()
    print(f"triggering SIGINT (what Ctrl+C does)...")
    server.handle_exit(signal.SIGINT, None)
    try:
        await asyncio.wait_for(serve_task, timeout=GRACE + 10)
    except asyncio.TimeoutError:
        print(f"FAIL: still serving after {GRACE + 10} s")
        server.force_exit()
        stop_evt.set()
        return 1
    except (asyncio.CancelledError, KeyboardInterrupt):
        # uvicorn re-raises the captured SIGINT after a clean shutdown;
        # the event loop surfaces it as cancellation of the main task.
        pass
    dt = time.time() - t0
    stop_evt.set()
    ok = dt <= GRACE + 4
    print(f"server exited in {dt:.2f} s (grace={GRACE} s)"
          + (" PASS" if ok else " FAIL: too slow"))
    return 0 if ok else 1


t0 = time.time()
try:
    rc = asyncio.run(main())
except KeyboardInterrupt:
    # uvicorn re-raises the captured SIGINT after a clean shutdown —
    # the normal Ctrl+C exit path.
    rc = 0 if time.time() - t0 <= GRACE + 8 else 1
sys.exit(rc)
