"""Pure display backlight policy plus an optional digital presence input."""
from datetime import datetime
from zoneinfo import ZoneInfo


def level_at(config, epoch, monotonic, last_seen):
    """Screen-only brightness; monotonic inactivity is immune to clock changes."""
    d, b = config["display"], config["brightness"]
    if not d["backlight_control"]:
        return 1.0
    active = d["screen_day"]
    if d["screen_schedule"]:
        clock = datetime.fromtimestamp(epoch, ZoneInfo(b["timezone"])).strftime("%H:%M")
        start, end = b["day_start"], b["night_start"]
        day = start <= clock < end if start < end else clock >= start or clock < end
        active = d["screen_day"] if day else d["screen_night"]
    if d["sensor"] == "none" or last_seen is None:
        return active  # failed or disabled sensor: fail bright, not silently blank
    elapsed = max(0, monotonic - last_seen)
    if elapsed >= d["blank_after"]:
        return 0.0
    if elapsed >= d["dim_after"]:
        return min(active, d["screen_dim"])
    return active


class DigitalPresence:
    def __init__(self, pin, gpio=None):
        if gpio is None:
            import RPi.GPIO as gpio
        self.gpio, self.pin = gpio, pin
        gpio.setmode(gpio.BCM)
        gpio.setup(pin, gpio.IN, pull_up_down=gpio.PUD_DOWN)

    def present(self):
        return bool(self.gpio.input(self.pin))

    def close(self):
        self.gpio.cleanup(self.pin)
