"""Optional screen output. Hardware and Pillow imports are deliberately lazy."""
import logging
import time
from datetime import datetime, timezone
from config import DISPLAYS
from weather import category

LOG = logging.getLogger(__name__)


def text_value(value, unit=""):
    return "--" if value is None else f"{value:g}{unit}"


def page_image(size, color, config, code, obs, now, raw=False, page=0):
    from PIL import Image, ImageDraw, ImageFont
    width, height = size
    image = Image.new("RGB" if color else "1", size, 0)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    foreground = (235, 245, 255) if color else 1
    state = category(obs, now, config["weather"])
    header = tuple(config["colors"][state]) if color else 1
    lines = []
    if obs is not None:
        observed = datetime.fromtimestamp(obs.epoch, timezone.utc).strftime("%H:%MZ")
        if raw:
            lines = [f"OBS {observed}", *obs.raw.split()]  # wrap below
            # Wrap entire report, preserving the groups.
            wrapped = []
            current = ""
            for word in obs.raw.split():
                candidate = f"{current} {word}".strip()
                if draw.textlength(candidate, font=font) > width - 4 and current:
                    wrapped.append(current)
                    current = word
                else:
                    current = candidate
            if current:
                wrapped.append(current)
            lines = [f"OBS {observed}"] + wrapped
        else:
            gust = f"G{text_value(obs.gust)}" if obs.gust is not None else ""
            direction = obs.direction if obs.direction.isascii() else "--"
            vis = "--" if obs.visibility in ("—", "M", "", "////") else obs.visibility + "SM"
            pressure = (f"SLP {text_value(obs.sea_level_hpa)}hPa" if obs.altimeter_inhg is None and obs.sea_level_hpa is not None
                        else f"ALT {text_value(obs.altimeter_inhg)}")
            lines = [f"{observed}  {state}",
                     f"W {direction}/{text_value(obs.wind)}{gust}KT",
                     f"VIS {vis}",
                     f"T {text_value(obs.temperature)} D {text_value(obs.dewpoint)}C",
                     pressure,
                     *[f"{cover} {text_value(base, 'ft')}" for cover, base in obs.clouds]]
            if obs.weather:
                lines.append(obs.weather)
    else:
        lines = ["NO METAR", "No observation"]
    # Fit to the actual controller's logical width and height, including rotations.
    row_height = 11
    lines_per_page = max(1, (height - 15) // row_height)
    start = (page % max(1, (len(lines) + lines_per_page - 1) // lines_per_page)) * lines_per_page
    title = f"{code} {state}"
    draw.text((2, 0), title, font=font, fill=header)
    for i, line in enumerate(lines[start:start + lines_per_page]):
        while line and draw.textlength(line, font=font) > width - 4:
            line = line[:-1]
        draw.text((2, 14 + i * row_height), line, font=font, fill=foreground)
    return image


def open_device(config):
    d = config["display"]
    profile = DISPLAYS[d["type"]]
    if d["type"] == "none":
        return None
    if not profile["supported"]:
        raise NotImplementedError(f"{profile['name']} driver is not implemented yet")
    from luma.core.interface.serial import i2c, spi
    from luma.oled import device
    if profile["bus"] == "i2c":
        serial = i2c(port=1, address=int(d["i2c_address"], 16))
    else:
        serial = spi(port=0, device=d["spi_cs"], gpio_DC=d["dc"], gpio_RST=d["reset"])
    width, height = profile["size"]
    return getattr(device, d["type"])(serial, width=width, height=height, rotate=d["rotation"] // 90)


def run_display(config, store, stop):
    d = config["display"]
    if d["type"] == "none":
        return
    dev = None
    try:
        dev = open_device(config)
        codes = d["airports"] or list(dict.fromkeys(
            config["airports"][p] for p in sorted(config["airports"], key=int)))
        if not codes:
            codes = ["MAP"]
        tick = 0
        while not stop.is_set():
            code = codes[tick % len(codes)]
            cycle = tick // len(codes)
            raw = d["mode"] == "raw" or (d["mode"] == "both" and cycle % 2 == 1)
            page = cycle // 2 if d["mode"] == "both" else cycle
            image = page_image(dev.size, dev.mode != "1", config, code,
                               store.snapshot().get(code), time.time(), raw, page)
            dev.display(image.convert(dev.mode))
            tick += 1
            stop.wait(d["interval"])
    except Exception:
        # Display failure must never terminate the LED / weather engine.
        LOG.exception("External display is unavailable; continuing without it")
    finally:
        if dev is not None:
            try:
                dev.cleanup()
            except Exception:
                LOG.exception("Display shutdown failed")
