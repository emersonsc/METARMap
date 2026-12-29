#!/usr/bin/env python3
"""METARMap v2 alpha — application and hardware test entry point."""
import argparse
import logging
from pathlib import Path
import signal
import threading
import time

from config import load
from guest import start_guest
from radar_service import RadarService
from aircraft import AircraftService
from display import run_display
from display_power import PresenceState
from led import OFF, Simulated, WS281x, brightness, frame, limit_frame
from weather import WeatherStore

LOG = logging.getLogger("metarmap")


def run(config, simulate, test_led=None, test_colors=False, *, stop=None, control=None, state_dir=None):
    stop = stop if stop is not None else threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    output = (Simulated if simulate else WS281x)(config)
    count = config["hardware"]["led_count"]
    guest = None
    try:
        if test_led is not None or test_colors:
            positions = [test_led - 1] if test_led is not None else range(count)
            for color in ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)):
                pixels = [OFF] * count
                for pos in positions:
                    pixels[pos] = color
                limited, amps, scale = limit_frame(pixels, config, config["brightness"]["day"])
                LOG.info("Testing RGB %s: estimated %.2f A, actual scale %.1f%%", color, amps, scale*100)
                output.show(limited)
                if stop.wait(2):
                    break
            return
        store = WeatherStore()
        ids = set(config["airports"].values())
        if not ids:
            LOG.warning("No airports mapped. Open the setup portal before expecting weather LEDs.")
        threading.Thread(target=store.run, args=(ids, config["weather"]["refresh_seconds"], stop),
                         name="weather", daemon=True).start()
        radar = RadarService(config, stop, physical=not simulate, web=config["guest"]["enabled"] or control is not None)
        aircraft = AircraftService(config, stop, state_dir=state_dir, start=bool(config["guest"]["enabled"] or control is not None))
        try:
            guest = start_guest(config, store, radar, aircraft)
            if guest:
                LOG.info("Read-only guest map at %s (%s access)", guest.url, config["guest"]["access"])
        except OSError as exc:
            LOG.warning("Guest map could not start; LED runtime continues: %s", exc)
        presence = PresenceState()
        if control is not None:
            from virtual_board import BoardView
            control.guest_status = "running" if guest else "unavailable" if config["guest"]["enabled"] else "disabled"
            control.attach(BoardView(config, store, radar, presence=presence, aircraft=aircraft))
        display_thread = None
        if not simulate and config["display"]["type"] != "none":
            display_thread = threading.Thread(target=run_display, args=(config, store, stop, radar, control.display_update if control else None, presence),
                                              name="display", daemon=True)
            display_thread.start()
        last_scale = None
        last_presence_factor = None
        while not stop.is_set():
            now, mono = time.time(), time.monotonic()
            phase_index, phase_elapsed = divmod(mono, config["weather"]["phase_seconds"])
            presence_factor = presence.led_factor(config, mono)
            if config["display"].get("led_dim_on_inactivity") and last_presence_factor != presence_factor:
                LOG.info("Map LEDs: %s", "inactivity dimming (20% of normal)" if presence_factor < 1 else "normal scheduled brightness")
                last_presence_factor = presence_factor
            phase = int(phase_index) % 3
            pixels, amps, scale = limit_frame(frame(config, store.snapshot(), now, phase, phase_elapsed),
                                                config, brightness(config, now), presence_factor)
            diagnostic = control.override(config) if control else None
            if diagnostic is not None:
                pixels, amps, scale = diagnostic
            if last_scale is None or abs(last_scale - scale) > 0.05:
                LOG.info("LED brightness %.1f%%, estimated current %.2f A", scale*100, amps)
                last_scale = scale
            output.show(pixels)
            stop.wait(0.05)  # Resolve the short lightning pulses; unchanged frames are skipped.
    finally:
        stop.set()
        output.close()
        if guest:
            guest.close()
        if "display_thread" in locals() and display_thread is not None:
            display_thread.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--check", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--test-led", type=int, metavar="ONE_BASED_POSITION")
    group.add_argument("--test-colors", action="store_true")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        c = load(args.config)
        if args.test_led is not None and not 1 <= args.test_led <= c["hardware"]["led_count"]:
            raise ValueError("Test LED is outside configured range")
        if args.check:
            LOG.info("Configuration valid: %d total LEDs, %d mapped airport LEDs",
                     c["hardware"]["led_count"], len(c["airports"]))
        else:
            run(c, args.simulate, args.test_led, args.test_colors, state_dir=args.config.parent)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"METARMap: {exc}\n")


if __name__ == "__main__":
    main()
