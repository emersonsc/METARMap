#!/usr/bin/env python3
"""systemd runtime: wait for setup, then operate hardware and the private bridge."""
import argparse
import logging
from pathlib import Path
import signal
import threading

from metarmap import run
from runtime_control import Bridge, Controller, read_config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--aircraft-state-dir", type=Path, default=None)
    parser.add_argument("--simulate", action="store_true", help="test without GPIO")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_:stop.set())
    control = Controller(stop)
    bridge = Bridge(args.socket, control)
    try:
        try:
            config = read_config(args.config)
            if config["guest"]["enabled"] and config["guest"]["port"] == 8080:
                raise ValueError("Guest port conflicts with installed setup portal port 8080")
        except FileNotFoundError:
            control.status = "waiting for setup"
            print("Waiting for initial setup; GPIO not initialized.", flush=True)
            stop.wait()
            return
        except (ValueError, OSError) as exc:
            control.status = "invalid settings"
            print(f"Configuration unavailable: {exc}; waiting for corrected setup.", flush=True)
            stop.wait()
            return
        run(config, args.simulate, stop=stop, control=control, state_dir=args.aircraft_state_dir or args.config.parent)
    finally:
        bridge.close()


if __name__ == "__main__":
    main()
