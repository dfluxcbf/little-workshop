"""Core's real entrypoint: `python -m core`. Loads the manifest,
reconnects to/launches every enabled pillar, then serves its own status
interface while reconciling pillar health on a background cadence.
"""

from __future__ import annotations

import os
import threading
import time

from common import serving
from common.loop_failures import LoopFailures
from common.manifest import load_manifest
from common.paths import Paths
from core.app import build_app
from core.supervisor import Supervisor


def main() -> None:
    paths = Paths.from_env()
    paths.ensure_layout()

    manifest = load_manifest(paths.manifest_path)
    supervisor = Supervisor(paths=paths, manifest=manifest)
    supervisor.startup()

    stop_event = threading.Event()

    def reconcile_loop() -> None:
        # Until 2026-12-02 one exception here ended supervision for good; now the next round retries, and
        # rounds that keep failing are an incident (REQ-000000735).
        failures = LoopFailures(paths, pillar="core", loop="pillar reconcile loop")
        while not stop_event.wait(manifest.crash_relaunch_interval_seconds):
            failures.run_round(supervisor.reconcile_once)

    thread = threading.Thread(target=reconcile_loop, daemon=True)
    thread.start()

    app = build_app(supervisor, paths)
    try:
        serving.serve(app, paths.core_socket_path)
    finally:
        stop_event.set()


if __name__ == "__main__":
    main()
