"""Optional screen output. Hardware and Pillow imports are deliberately lazy."""
import logging
import time
import threading
from datetime import datetime, timezone
from config import DISPLAYS, STATION_PAGES, REGIONAL_PAGES, physical_radar_enabled, radar_loop_seconds
from display_power import DigitalPresence, level_at
from weather import category

LOG = logging.getLogger(__name__)
PIR_WARMUP_SECONDS = 60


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
    if d["type"] == "st7796":
        from tft import TFTDisplay
        return TFTDisplay(d)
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


def run_display(config, store, stop, radar_service=None, telemetry=None, presence=None):
    d = config["display"]
    if d["type"] == "none":
        return
    dev = None
    try:
        dev = open_device(config)
        if d["type"] == "st7796":
            run_tft(config, store, stop, dev, radar_service, telemetry, presence)
            return
        codes = d["airports"] or list(dict.fromkeys(
            config["airports"][p] for p in sorted(config["airports"], key=int)))
        if not codes:
            codes = ["MAP"]
        tick = 0
        while not stop.is_set():
            mode, code, page = display_selection(config, codes, tick)
            raw = mode == "raw"
            image = page_image(dev.size, dev.mode != "1", config, code,
                               store.snapshot().get(code), time.time(), raw, page)
            dev.display(image.convert(dev.mode))
            if telemetry: telemetry(image=image, level=1.0)
            tick += 1
            stop.wait(d["interval"])
    except Exception:
        # Display failure must never terminate the LED / weather engine.
        LOG.exception("External display is unavailable; continuing without it")
        if telemetry: telemetry(status="display error")
    finally:
        if presence is not None:
            presence.clear()
        if dev is not None:
            try:
                dev.cleanup()
            except Exception:
                LOG.exception("Display shutdown failed")


def tft_modes(mode, radar_enabled=False):
    modes = ("decoded", "summary", "alerts", "raw", "status") if mode == "rotate" else (
        ("decoded", "raw") if mode == "both" else (mode,))
    if mode == "rotate" and radar_enabled:
        modes += ("radar",)
    return modes


def tft_selection(mode, codes, tick, radar_enabled=False):
    """Return the page type, airport and pagination counter for a display tick."""
    modes = tft_modes(mode, radar_enabled)
    cycle, part = divmod(tick, len(modes))
    selected = modes[part]
    page = cycle if selected in ("summary", "alerts", "status") else cycle // len(codes)
    return selected, codes[cycle % len(codes)], page


def rotation_playlist(config, codes):
    """Station pages in configured airport order, then each regional page once."""
    selected = config["display"]["pages"]
    return [(mode, code) for code in codes for mode in STATION_PAGES if mode in selected] + [
        (mode, codes[0]) for mode in REGIONAL_PAGES if mode in selected]


def display_selection(config, codes, tick):
    """Select a physical or simulated page, preserving legacy rotation modes."""
    d = config["display"]
    if d["mode"] == "custom":
        playlist = rotation_playlist(config, codes)
        cycle, part = divmod(tick, len(playlist))
        mode, code = playlist[part]
        return mode, code, cycle
    if d["type"] == "st7796":
        return tft_selection(d["mode"], codes, tick, physical_radar_enabled(config))
    cycle, index = divmod(tick, len(codes))
    mode = "raw" if d["mode"] == "raw" or (d["mode"] == "both" and cycle % 2) else "decoded"
    return mode, codes[index], cycle // 2 if d["mode"] == "both" else cycle


def page_duration(config, mode):
    if mode == "radar" and config["radar"]["animate"]:
        return 2 * radar_loop_seconds(config)
    return config["display"]["interval"]


def preview_selection(config, codes, elapsed):
    """Use the physical display's nominal page lengths, including legacy radar."""
    d = config["display"]
    if d["mode"] != "custom":
        if physical_radar_enabled(config):
            modes = tft_modes(d["mode"], True)
            durations = [page_duration(config, mode) for mode in modes]
            cycle, offset = divmod(elapsed, sum(durations))
            for part, duration in enumerate(durations):
                if offset < duration:
                    return (*display_selection(config, codes, int(cycle)*len(modes)+part), offset)
                offset -= duration
        tick = int(elapsed / d["interval"])
        return (*display_selection(config, codes, tick), elapsed % d["interval"])
    playlist = rotation_playlist(config, codes)
    durations = [page_duration(config, mode) for mode, _ in playlist]
    cycle, offset = divmod(elapsed, sum(durations))
    for (mode, code), duration in zip(playlist, durations):
        if offset < duration:
            return mode, code, int(cycle), offset
        offset -= duration
    raise RuntimeError("Invalid display rotation")


def run_tft(config, store, stop, dev, radar_service=None, telemetry=None, presence=None):
    """Poll the sensor independently of page interval; never pause weather or LEDs."""
    from tft_pages import tft_page
    d = config["display"]
    codes = d["airports"] or list(dict.fromkeys(
        config["airports"][p] for p in sorted(config["airports"], key=int))) or ["MAP"]
    sensor = None
    last_seen = None
    ready_at = 0.0
    tick = 0
    next_render = 0.0
    last_level = None
    radar_enabled = physical_radar_enabled(config)
    radar_cache, radar_thread, radar_error = None, None, ""
    radar_stop = threading.Event()
    active_mode, radar_next, radar_step = None, 0.0, 0
    radar_animate = config.get("radar", {}).get("animate", False)
    loop_seconds = radar_loop_seconds(config) if radar_enabled and radar_animate else None
    try:
        if radar_enabled and radar_service is not None:
            radar_cache, radar_error = radar_service.cache, radar_service.error
        elif radar_enabled:
            try:
                from radar import make_cache
                radar_cache = make_cache(config)
                radar_thread = threading.Thread(target=radar_cache.run, args=(radar_stop,),
                                                daemon=True, name="radar")
                radar_thread.start()
            except Exception as exc:
                radar_error = str(exc)
                LOG.warning("Radar unavailable; other pages continue: %s", exc)
        if d["sensor"] != "none":
            try:
                sensor = DigitalPresence(d["sensor_gpio"])
                # Start inactivity counting after PIR stabilization, without
                # blocking page rendering or the LED/weather runtime.
                warmup = PIR_WARMUP_SECONDS if d["sensor"] == "pir" else 0
                ready_at = time.monotonic() + warmup
                last_seen = ready_at
                if warmup:
                    LOG.info("PIR stabilizing for %d seconds", warmup)
            except Exception:
                LOG.exception("Presence sensor unavailable; screen remains active")
        while not stop.is_set():
            mono, now = time.monotonic(), time.time()
            if sensor is not None:
                try:
                    if mono >= ready_at and sensor.present():
                        last_seen = mono
                except Exception:
                    LOG.exception("Presence sensor failed; screen remains active")
                    try:
                        sensor.close()
                    except Exception:
                        LOG.exception("Presence sensor cleanup failed")
                    finally:
                        sensor, last_seen = None, None
            if presence is not None:
                if sensor is not None:
                    presence.publish(last_seen, mono)
                else:
                    presence.clear()
            level = level_at(config, now, mono, last_seen)
            if level > 0:
                if mono >= next_render or last_level == 0:
                    active_mode, code, page = display_selection(config, codes, tick)
                    tick += 1
                    next_render = mono+page_duration(config, active_mode)
                    if active_mode == "radar":
                        radar_step, radar_next = 0, mono
                        if loop_seconds is not None:
                            # Advance only after both loops have been rendered and
                            # their final frame held, even if SPI drawing runs slowly.
                            next_render = float("inf")
                    else:
                        image = tft_page(dev.size, config, code, store.snapshot(), now, active_mode, page)
                        dev.display(image)
                        if telemetry: telemetry(image=image)
                if active_mode == "radar" and mono >= radar_next:
                    from radar import render
                    image = render(radar_cache, radar_step, error=radar_error,
                                   animate=radar_animate, loop_seconds=loop_seconds)
                    dev.display(image)
                    if telemetry: telemetry(image=image)
                    radar_step += 1
                    radar_next = time.monotonic()+1
                    if loop_seconds is not None and radar_step >= 2*loop_seconds:
                        next_render = radar_next
            if level != last_level:
                dev.set_brightness(level)
                if telemetry: telemetry(level=level)
                LOG.info("Screen brightness %.0f%%", level * 100)
                last_level = level
            stop.wait(.2)
    finally:
        if presence is not None:
            presence.clear()
        radar_stop.set()
        if radar_thread is not None:
            radar_thread.join(timeout=1)
        if sensor is not None:
            sensor.close()
