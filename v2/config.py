"""Validated configuration shared by the setup portal and runtime."""
from __future__ import annotations

from copy import deepcopy
from datetime import time
import json
import math
import os
from pathlib import Path
import re
import tempfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from aircraft import DEFAULTS as AIRCRAFT_DEFAULTS, normalize_config as normalize_aircraft


LEGEND_ITEMS = ("VFR", "MVFR", "IFR", "LIFR", "THUNDER", "WIND", "HIGH_WIND", "STALE", "UNKNOWN", "PARTIAL")
PALETTE = {
    "VFR": [0, 255, 0], "MVFR": [0, 0, 255], "IFR": [255, 0, 0],
    "LIFR": [255, 0, 255], "THUNDER": [255, 255, 255],
    "HIGH_WIND": [255, 255, 0], "STALE": [255, 90, 0], "UNKNOWN": [80, 80, 80],
    "PARTIAL": [0, 255, 255],
}
DISPLAYS = {
    "none": {"name": "None", "size": [0, 0], "bus": None, "supported": True},
    "ssd1306": {"name": '0.96" SSD1306', "size": [128, 64], "bus": "i2c", "supported": True},
    "ssd1309": {"name": '2.42" SSD1309', "size": [128, 64], "bus": "i2c", "supported": True},
    "ssd1351": {"name": '1.5" SSD1351', "size": [128, 128], "bus": "spi", "supported": True},
    "st7796": {"name": '3.5" ST7796', "size": [320, 480], "bus": "spi", "supported": True, "experimental": True},
}


DISPLAY_MODES = ("decoded", "raw", "both", "summary", "alerts", "status", "rotate", "radar", "custom")
TFT_MODES = ("decoded", "raw", "summary", "alerts", "status", "radar")
STATION_PAGES = ("decoded", "raw")
REGIONAL_PAGES = ("summary", "alerts", "status", "radar")


def radar_loop_seconds(config):
    """One one-second slot per six-minute observation, plus a latest-frame hold."""
    return config["radar"]["history_minutes"] // 6 + 2


def physical_radar_enabled(config):
    d = config["display"]
    return (d["type"] == "st7796" and d["rotation"] in (90, 270)
            and config.get("radar", {}).get("enabled", False)
            and ("radar" in d.get("pages", []) if d["mode"] == "custom"
                 else d["mode"] in ("rotate", "radar")))


GUEST_DEFAULTS = {"enabled": False, "title": "METARMap", "access": "local", "port": 8081}

RADAR_DEFAULTS = {"enabled": False, "web_enabled": False, "animate": True, "history_minutes": 30,
                  "region": "auto", "bounds": [-92.2, 40.8, -80.4, 48.1]}

DISPLAY_DEFAULTS = {
    "spi_hz": 8000000, "tft_bgr": True, "tft_invert": False,
    "backlight_control": False, "backlight_gpio": 17, "backlight_active_high": True,
    "backlight_pwm_hz": 500,
    "screen_schedule": True, "screen_day": 1.0, "screen_night": 0.25,
    "screen_dim": 0.20, "sensor": "none", "sensor_gpio": 23,
    "dim_after": 300, "blank_after": 600, "led_dim_on_inactivity": False,
}


def defaults():
    return {
        "version": 1,
        "hardware": {"led_count": 180, "gpio": 18, "order": "RGB", "frequency_hz": 800000,
                     "max_pixel_ma": 60, "idle_pixel_ma": 1, "led_budget_amps": 5.5},
        "legend": {"location": "none", "items": list(LEGEND_ITEMS[:7]), "positions": {}},
        "airports": {},
        "weather": {"refresh_seconds": 300, "stale_minutes": 90, "expire_minutes": 180,
                    "wind_knots": 15, "high_wind_knots": 25, "wind_animation": True,
                    "thunder_animation": True, "gust_always": False, "wind_effect": "blink",
                    "phase_seconds": 1.0},
        "brightness": {"day": 0.4, "night": 0.08, "timezone": "America/Detroit",
                       "day_start": "07:00", "night_start": "19:00"},
        "display": {"type": "none", "rotation": 0, "interval": 10, "i2c_address": "0x3c",
                    "spi_cs": 0, "dc": 25, "reset": 24, "mode": "decoded", "airports": [],
                    **deepcopy(DISPLAY_DEFAULTS)},
        "colors": deepcopy(PALETTE),
        "radar": deepcopy(RADAR_DEFAULTS),
        "aircraft": deepcopy(AIRCRAFT_DEFAULTS),
        "guest": deepcopy(GUEST_DEFAULTS),
        "station_metadata": {},
    }


def integer(x, lo, hi, field):
    if type(x) is not int or not lo <= x <= hi:
        raise ValueError(f"{field} must be an integer between {lo} and {hi}")
    return x


def number(x, lo, hi, field):
    if type(x) not in (int, float) or not math.isfinite(x) or not lo <= x <= hi:
        raise ValueError(f"{field} must be between {lo} and {hi}")
    return x


def choice(x, choices, field):
    if x not in choices:
        raise ValueError(f"Invalid {field}: {x}")
    return x


def boolean(x, field):
    if type(x) is not bool:
        raise ValueError(f"{field} must be true or false")


def station(x):
    if not isinstance(x, str) or not re.fullmatch(r"[A-Z0-9]{3,4}", x.strip().upper()) or x.strip().upper() == "NULL":
        raise ValueError(f"Invalid station identifier: {x}")
    return x.strip().upper()


def legend_positions(config):
    count = config["hardware"]["led_count"]
    legend = config["legend"]
    location = choice(legend["location"], ("beginning", "end", "custom", "none"), "legend location")
    items = legend["items"]
    if not isinstance(items, list) or any(i not in LEGEND_ITEMS for i in items) or len(set(items)) != len(items):
        raise ValueError("Legend indicators must be unique and recognized")
    if location == "none":
        return {}
    if not items or len(items) > count:
        raise ValueError("Legend must contain at least one indicator and fit the LED count")
    if location == "custom":
        if not isinstance(legend["positions"], dict) or set(legend["positions"]) != set(items):
            raise ValueError("Assign one custom position to every selected legend indicator")
        positions = {i: integer(legend["positions"][i], 1, count, f"{i} LED") for i in items}
    else:
        start = 1 if location == "beginning" else count - len(items) + 1
        positions = {i: start + j for j, i in enumerate(items)}
    if len(set(positions.values())) != len(positions):
        raise ValueError("Legend positions must be unique")
    return positions


def validate(raw):
    """Return a new normalized configuration; do not mutate the caller's data."""
    c = deepcopy(raw)
    try:
        integer(c["version"], 1, 1, "Configuration version")
        h, w, b, d = (c[k] for k in ("hardware", "weather", "brightness", "display"))
        count = integer(h["led_count"], 1, 2000, "Total LED count")
        choice(h["gpio"], (12, 18), "LED GPIO (PWM)")
        choice(h["order"], ("RGB", "RBG", "GRB", "GBR", "BRG", "BGR"), "color order")
        choice(h["frequency_hz"], (400000, 800000), "LED frequency")
        number(h["max_pixel_ma"], 1, 100, "Maximum RGB current per pixel")
        number(h["idle_pixel_ma"], 0, 10, "Idle current per pixel")
        number(h["led_budget_amps"], 0.1, 100, "LED current budget")
        if count * h["idle_pixel_ma"] / 1000 > h["led_budget_amps"]:
            raise ValueError("Idle pixel current alone exceeds LED budget")
        reserved = set(legend_positions(c).values())
        if not isinstance(c["airports"], dict):
            raise ValueError("Airport assignments must be an object of LED positions to station IDs")
        normalized = {}
        for key, code in c["airports"].items():
            if not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]*", key):
                raise ValueError("Airport LED positions must be positive whole numbers")
            pos = integer(int(key), 1, count, "Airport position")
            if pos in reserved:
                raise ValueError(f"Airport LED {pos} overlaps the legend")
            normalized[str(pos)] = station(code)
        c["airports"] = normalized
        # Older configurations remain private by default. Only exact mapped
        # station metadata is retained, e.g. for stations without recent METARs.
        g = c.setdefault("guest", {})
        if not isinstance(g, dict):
            raise ValueError("Guest settings must be an object")
        for key, value in GUEST_DEFAULTS.items():
            g.setdefault(key, value)
        boolean(g["enabled"], "Guest map enabled")
        choice(g["access"], ("local", "lan"), "Guest map access")
        integer(g["port"], 1024, 65535, "Guest map port")
        if not isinstance(g["title"], str) or not 1 <= len(g["title"].strip()) <= 80:
            raise ValueError("Guest map title must contain 1–80 characters")
        g["title"] = g["title"].strip()
        c["guest"] = {key:g[key] for key in GUEST_DEFAULTS}
        c["aircraft"] = normalize_aircraft(c.get("aircraft", {}))
        meta = c.get("station_metadata", {})
        if not isinstance(meta, dict):
            raise ValueError("Station metadata must be an object")
        cleaned = {}
        for code in set(normalized.values()):
            entry = meta.get(code)
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            loc = entry.get("location")
            result = {"name": name[:160] if isinstance(name, str) and name else code}
            if (isinstance(loc, list) and len(loc) == 2
                    and all(type(x) in (int, float) and math.isfinite(x) for x in loc)
                    and -90 <= loc[0] <= 90 and -180 <= loc[1] <= 180):
                result["location"] = loc
            cleaned[code] = result
        c["station_metadata"] = cleaned
        integer(w["refresh_seconds"], 60, 3600, "Weather refresh")
        integer(w["stale_minutes"], 1, 1440, "Stale threshold")
        integer(w["expire_minutes"], w["stale_minutes"] + 1, 2880, "Expiration threshold")
        number(w["wind_knots"], 1, 200, "Wind threshold")
        number(w["high_wind_knots"], w["wind_knots"], 200, "High wind threshold")
        number(w["phase_seconds"], 0.5, 10, "Animation phase duration")
        choice(w["wind_effect"], ("fade", "blink"), "wind effect")
        for key in ("wind_animation", "thunder_animation", "gust_always"):
            boolean(w[key], key)
        for key in ("day", "night"):
            number(b[key], 0, 1, f"{key} brightness")
        try:
            ZoneInfo(b["timezone"])
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Unknown time zone or missing time zone data. On Windows install tzdata.") from exc
        for key in ("day_start", "night_start"):
            if not re.fullmatch(r"\d{2}:\d{2}", b[key]):
                raise ValueError("Brightness times must be HH:MM")
            time.fromisoformat(b[key])
        # Upgrade existing v1 configurations without claiming additional pins.
        for key, value in DISPLAY_DEFAULTS.items():
            d.setdefault(key, deepcopy(value))
        choice(d["type"], DISPLAYS, "display type")
        choice(d["rotation"], (0, 90, 180, 270), "display rotation")
        integer(d["interval"], 5, 120, "Display rotation interval")
        choice(d["mode"], DISPLAY_MODES if d["type"] in ("st7796", "none")
               else ("decoded", "raw", "both", "custom"), "display mode")
        radar = c.setdefault("radar", {})
        if not isinstance(radar, dict):
            raise ValueError("Radar settings must be an object")
        for key, value in RADAR_DEFAULTS.items():
            radar.setdefault(key, deepcopy(value))
        boolean(radar["enabled"], "Radar enabled")
        boolean(radar["web_enabled"], "Web radar enabled")
        boolean(radar["animate"], "Radar animation")
        integer(radar["history_minutes"], 30, 60, "Radar history (minutes)")
        choice(radar["history_minutes"], (30, 60), "Radar history (minutes)")
        choice(radar["region"], ("auto", "custom"), "Radar region")
        bounds = radar["bounds"]
        if not isinstance(bounds, list) or len(bounds) != 4:
            raise ValueError("Radar bounds must be west, south, east, north")
        west, south, east, north = bounds
        number(west, -180, 180, "Radar west longitude")
        number(east, -180, 180, "Radar east longitude")
        number(south, -80, 80, "Radar south latitude")
        number(north, -80, 80, "Radar north latitude")
        if not (west < east and south < north) or east-west > 100 or north-south > 45:
            raise ValueError("Radar bounds must be increasing and regional (no antimeridian crossing)")
        if radar["enabled"] and (d["type"] != "st7796" or d["rotation"] not in (90,270)):
            raise ValueError("Radar currently requires an ST7796 in landscape orientation")
        if d["mode"] == "radar" and not radar["enabled"]:
            raise ValueError("Enable radar before selecting the radar page")
        if d["mode"] == "custom":
            allowed = STATION_PAGES + REGIONAL_PAGES if d["type"] == "st7796" else STATION_PAGES
            pages = d.get("pages")
            if (not isinstance(pages, list) or not pages
                    or any(page not in allowed for page in pages)
                    or len(set(pages)) != len(pages)):
                raise ValueError("Select at least one unique, supported display page")
            if d["type"] == "none":
                raise ValueError("Custom display pages require a display")
            if ("radar" in pages) != radar["enabled"]:
                raise ValueError("Radar page selection must match the TFT radar setting")
            # Consistent layout order, independent of checkbox click order.
            d["pages"] = [page for page in STATION_PAGES + REGIONAL_PAGES if page in pages]
        else:
            d.pop("pages", None)
        c["radar"] = {key:radar[key] for key in RADAR_DEFAULTS}
        integer(d["spi_hz"], 1000000, 32000000, "TFT SPI clock")
        integer(d["backlight_pwm_hz"], 100, 1000, "Backlight PWM frequency")
        for key in ("tft_bgr", "tft_invert", "backlight_control", "backlight_active_high", "screen_schedule", "led_dim_on_inactivity"):
            boolean(d[key], key)
        for key in ("screen_day", "screen_night", "screen_dim"):
            number(d[key], 0, 1, key)
        choice(d["sensor"], ("none", "pir", "mmwave"), "presence sensor")
        for key in ("backlight_gpio", "sensor_gpio"):
            integer(d[key], 4, 27, key)
        integer(d["dim_after"], 5, 86400, "Dim after")
        integer(d["blank_after"], d["dim_after"] + 1, 86400, "Blank after")
        if d["type"] != "st7796" and (d["backlight_control"] or d["sensor"] != "none"):
            raise ValueError("Managed backlight and presence sensing currently require the ST7796")
        if d["sensor"] != "none" and not d["backlight_control"]:
            raise ValueError("Presence sensing requires verified backlight control")
        if d["led_dim_on_inactivity"] and (d["sensor"] == "none" or not d["backlight_control"]):
            raise ValueError("LED inactivity dimming requires a configured presence sensor")
        choice(d["i2c_address"], ("0x3c", "0x3d"), "I2C address")
        choice(d["spi_cs"], (0, 1), "SPI chip select")
        for key in ("dc", "reset"):
            integer(d[key], 4, 27, key)
        if DISPLAYS[d["type"]]["bus"] == "spi":
            pins = [h["gpio"], 10, 11, 8 if d["spi_cs"] == 0 else 7, d["dc"], d["reset"]]
            if d["type"] == "st7796":
                # Reserve SPI0 pins even in write-only mode, including unused MISO/CE1.
                pins = [h["gpio"], 7, 8, 9, 10, 11, d["dc"], d["reset"]]
                if d["backlight_control"]:
                    pins.append(d["backlight_gpio"])
                if d["sensor"] != "none":
                    pins.append(d["sensor_gpio"])
            if len(set(pins)) != len(pins):
                raise ValueError("GPIO conflict between LEDs, display, backlight or sensor")
        if not isinstance(d["airports"], list):
            raise ValueError("Display airports must be a list")
        d["airports"] = list(dict.fromkeys(station(s) for s in d["airports"]))
        unmapped = set(d["airports"]) - set(normalized.values())
        if unmapped:
            raise ValueError("Display airport list must use mapped airports: " + ", ".join(sorted(unmapped)))
        # Upgrade older saved v1 palettes without changing their colors or legend mapping.
        if isinstance(c["colors"], dict):
            c["colors"].setdefault("PARTIAL", deepcopy(PALETTE["PARTIAL"]))
        if set(c["colors"]) != set(PALETTE):
            raise ValueError("Configuration must define all flight and alert colors")
        for label, rgb in c["colors"].items():
            if not isinstance(rgb, list) or len(rgb) != 3:
                raise ValueError(f"Invalid RGB color for {label}")
            for channel in rgb:
                integer(channel, 0, 255, label)
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError(f"Invalid or missing configuration field: {exc}") from exc
    return c


def import_airports(config, lines, reverse=False):
    """Import list slots in forward or reverse order, skipping reserved legend LEDs."""
    boolean(reverse, "Reverse airport list")
    c = validate(config)
    reserved = set(legend_positions(c).values())
    available = [p for p in range(1, c["hardware"]["led_count"] + 1) if p not in reserved]
    codes = [line.strip().upper() for line in lines.splitlines() if line.strip()]
    if len(codes) > len(available):
        raise ValueError("Airport file has more slots than available LEDs")
    if reverse:
        codes.reverse()  # Reverse entire physical slot sequence, including NULL gaps.
    return {str(p): station(code) for p, code in zip(available, codes) if code != "NULL"}


def load(path):
    return validate(json.loads(Path(path).read_text(encoding="utf-8")))


def save(path, config):
    c = validate(config)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic replace: a failed write cannot truncate an existing configuration.
    fd, tmp = tempfile.mkstemp(prefix=".metarmap-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(c, file, indent=2, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return c
