"""Pure RGB rendering and a configurable estimated current cap."""
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from config import legend_positions
from weather import category

OFF = (0, 0, 0)
LOG = logging.getLogger(__name__)


def brightness(config, now):
    b = config["brightness"]
    clock = datetime.fromtimestamp(now, ZoneInfo(b["timezone"])).strftime("%H:%M")
    start, end = b["day_start"], b["night_start"]
    day = start <= clock < end if start < end else (clock >= start or clock < end)
    return b["day"] if day else b["night"]


def wind_effect(base, weather):
    return tuple(c // 3 for c in base) if weather["wind_effect"] == "fade" else OFF


def lightning_color(base, flash, elapsed):
    """Two brief pulses at most in the thunder phase, spaced 0.5 s apart."""
    # Keep the familiar base color between flashes; no sustained rapid strobe.
    return flash if 0 <= elapsed < 0.18 or 0.5 <= elapsed < 0.68 else base


def airport_color(config, obs, now, phase, phase_elapsed=0.0):
    w, c = config["weather"], config["colors"]
    state = category(obs, now, w)
    base = tuple(c[state])
    if state in ("STALE", "UNKNOWN") or phase == 0:
        return base
    if w["thunder_animation"] and obs.thunder and phase == 1:
        return lightning_color(base, tuple(c["THUNDER"]), phase_elapsed)
    if w["wind_animation"] and phase == 2:
        peak = max((x for x in (obs.wind, obs.gust) if x is not None), default=0)
        if peak >= w["high_wind_knots"]:
            return tuple(c["HIGH_WIND"])
        if peak >= w["wind_knots"] or (w["gust_always"] and obs.gust is not None and obs.gust > 0):
            return wind_effect(base, w)
    return base


def legend_color(config, item, phase, phase_elapsed=0.0):
    w, c = config["weather"], config["colors"]
    base = tuple(c["VFR"])
    if item == "THUNDER":
        return (lightning_color(OFF, tuple(c[item]), phase_elapsed) if phase == 1 else OFF) if w["thunder_animation"] else OFF
    if item == "HIGH_WIND":
        return (tuple(c[item]) if phase == 2 else base) if w["wind_animation"] else OFF
    if item == "WIND":
        return (wind_effect(base, w) if phase == 2 else base) if w["wind_animation"] else OFF
    return tuple(c[item])


def frame(config, reports, now, phase, phase_elapsed=0.0):
    pixels = [OFF] * config["hardware"]["led_count"]
    for pos, code in config["airports"].items():
        pixels[int(pos) - 1] = airport_color(config, reports.get(code), now, phase, phase_elapsed)
    for item, pos in legend_positions(config).items():
        pixels[pos - 1] = legend_color(config, item, phase, phase_elapsed)
    return pixels


def limit_frame(pixels, config, level, presence_factor=1.0):
    """Scale RGB BEFORE output. Model each channel plus per-pixel idle allowance.
    Apply optional inactivity dimming after the normal current-limited scale.
    This is an estimate, not electrical protection or actual current measurement.
    """
    h = config["hardware"]
    idle = len(pixels) * h["idle_pixel_ma"] / 1000
    per_channel = h["max_pixel_ma"] / 3000
    active = sum(sum(rgb) for rgb in pixels) / 255 * per_channel
    normal_scale = min(level, max(0, h["led_budget_amps"] - idle) / active) if active else level
    scale = normal_scale * presence_factor
    if presence_factor < 1:
        # A normally visible channel stays visible even if its dimmed value
        # would round to zero. Never exceed its normal, current-limited output.
        output = [tuple(max(int(channel * scale), 1 if int(channel * normal_scale) > 0 else 0)
                        for channel in rgb) for rgb in pixels]
    else:
        output = [tuple(int(channel * scale) for channel in rgb) for rgb in pixels]
    amps = idle + sum(sum(rgb) for rgb in output) / 255 * per_channel
    return output, amps, scale


class Simulated:
    def __init__(self, _config):
        self.last = None

    def show(self, pixels):
        if self.last != pixels:
            LOG.debug("Frame: %s", pixels)
            self.last = list(pixels)

    def close(self):
        pass


class WS281x:
    def __init__(self, config):
        # Hardware imports only occur when a real LED strip is requested.
        from rpi_ws281x import PixelStrip, ws
        self.ws = ws
        h = config["hardware"]
        order = getattr(ws, "WS2811_STRIP_" + h["order"])
        self.strip = PixelStrip(h["led_count"], h["gpio"], h["frequency_hz"],
                                10, False, 255, 0, order)
        self.strip.begin()
        self.count = h["led_count"]
        self.last = None

    def show(self, pixels):
        from rpi_ws281x import Color
        if pixels == self.last:
            return
        for idx, rgb in enumerate(pixels):
            self.strip.setPixelColor(idx, Color(*rgb))
        self.strip.show()
        self.last = list(pixels)

    def close(self):
        self.show([OFF] * self.count)
