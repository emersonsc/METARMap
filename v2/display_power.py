"""Pure display backlight policy plus an optional digital presence input."""
from datetime import datetime
from zoneinfo import ZoneInfo
from threading import Lock

LED_IDLE_FACTOR = 0.20
# If the display thread stops sampling, restore normal LEDs rather than latching
# a stale inactivity state. Screen rendering and sensor polling are normally <1 s.
PRESENCE_SAMPLE_TIMEOUT = 10


class PresenceState:
    """One sensor owner publishes observations to the LED loop and private view."""
    def __init__(self):
        self._lock = Lock()
        self._last_seen = None
        self._sample_at = None

    def publish(self, last_seen, sample_at):
        with self._lock:
            self._last_seen, self._sample_at = last_seen, sample_at

    def clear(self):
        self.publish(None, None)

    def led_factor(self, config, monotonic):
        d = config["display"]
        if not d.get("led_dim_on_inactivity", False) or d["sensor"] == "none":
            return 1.0
        with self._lock:
            last_seen, sample_at = self._last_seen, self._sample_at
        if last_seen is None or sample_at is None or monotonic-sample_at > PRESENCE_SAMPLE_TIMEOUT:
            return 1.0
        return LED_IDLE_FACTOR if monotonic-last_seen >= d["dim_after"] else 1.0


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
