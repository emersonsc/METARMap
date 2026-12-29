"""Optional MSC GeoMet regional radar cache and TFT renderer. No GPIO claims."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import logging
import math
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw, ImageFont

LOG = logging.getLogger(__name__)

# MSC GeoMet official WMS documentation:
# https://eccc-msc.github.io/open-data/en/msc-data/obs_radar/readme_radar_geomet/
# Rain-scale precipitation intensity is not a precipitation-type classifier.
WMS_URL = "https://geo.weather.gc.ca/geomet"
RADAR = "RADAR_1KM_RRAI"
COVERAGE = "RADAR_COVERAGE_RRAI.INV"
DISPLAY_SIZE = (480, 320)
MAP_SIZE = (480, 239)
MAP_Y = 44
# West, south, east, north; expanded to match the display aspect ratio.
REGION = (-92.2, 40.8, -80.4, 48.1)
FRAME_COUNT = 6
REFRESH_SECONDS = 360
STALE_SECONDS = 20 * 60
TIMEOUT = 15
MAX_BYTES = 8 * 1024 * 1024
ROOT = Path(__file__).resolve().parent
BG = "#101820"
LAND = "#34434c"
WATER = "#152e43"
LINE = "#90a3ac"
WHITE = "#f3f6f8"
MUTED = "#b8c7d1"
WARN = "#ffbe68"
CITIES = (
    ("Thunder Bay", -89.25, 48.38),
    ("Sault Ste. Marie", -84.35, 46.50),
    ("Green Bay", -88.02, 44.51),
    ("Milwaukee", -87.91, 43.04),
    ("Chicago", -87.63, 41.88),
    ("Detroit", -83.05, 42.33),
    ("Toronto", -79.38, 43.65),
)


def utc_now():
    return datetime.now(timezone.utc)


def utc_text(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value):
    value = value.strip()
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Radar time has no UTC offset")
    return result.astimezone(timezone.utc)


def interval_delta(value):
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value)
    if not match:
        raise ValueError(f"Unsupported radar time interval: {value}")
    delta = timedelta(
        hours=int(match[1] or 0),
        minutes=int(match[2] or 0),
        seconds=int(match[3] or 0),
    )
    if delta.total_seconds() <= 0:
        raise ValueError("Radar interval must be positive")
    return delta


def radar_times(xml, limit=FRAME_COUNT, now=None):
    """Parse exact advertised WMS timestamps, never infer from fetch time."""
    root = ET.fromstring(xml)
    now = now or utc_now()
    for layer in root.findall(".//{*}Layer"):
        name = layer.find("{*}Name")
        if name is None or (name.text or "").strip() != RADAR:
            continue
        for dim in layer.findall("{*}Dimension"):
            if dim.get("name", "").lower() != "time":
                continue
            times = set()
            for part in (dim.text or "").split(","):
                part = part.strip()
                if not part:
                    continue
                fields = part.split("/")
                if len(fields) == 3:
                    start, end = map(parse_time, fields[:2])
                    step = interval_delta(fields[2])
                    if start > end:
                        raise ValueError("Radar time range is reversed")
                    # Step backward from the last grid time, bounded in size.
                    last = start + ((end - start) // step) * step
                    for i in range(limit + 2):
                        stamp = last - i * step
                        if stamp >= start:
                            times.add(stamp)
                elif len(fields) == 1:
                    times.add(parse_time(part))
                else:
                    raise ValueError("Unsupported radar time dimension")
            if not times:
                default = dim.get("default", "")
                if default and default.lower() != "current":
                    times.add(parse_time(default))
            valid = sorted(t for t in times if t <= now + timedelta(minutes=2))
            if valid:
                return valid[-limit:]
    raise ValueError("No usable observation times advertised by MSC GeoMet")


def fetch(params, accept):
    url = WMS_URL + "?" + urlencode(params)
    req = Request(url, headers={
        "User-Agent": "METARMap-v2-radar-bench-test/1.0",
        "Accept": accept,
    })
    with urlopen(req, timeout=TIMEOUT) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Radar response exceeded size limit")
    return data


def available_times(limit):
    xml = fetch({
        "SERVICE": "WMS", "VERSION": "1.3.0",
        "REQUEST": "GetCapabilities", "layer": RADAR,
    }, "application/xml,text/xml,*/*")
    return radar_times(xml, limit)


def mercator(lon, lat):
    lat = max(-85.05112878, min(85.05112878, lat))
    r = 6378137.0
    return (r * math.radians(lon),
            r * math.asinh(math.tan(math.radians(lat))))


def map_bounds(region=REGION, size=MAP_SIZE):
    left, bottom = mercator(region[0], region[1])
    right, top = mercator(region[2], region[3])
    aspect = size[0] / size[1]
    if (right - left) / (top - bottom) < aspect:
        mid = (left + right) / 2
        half = (top - bottom) * aspect / 2
        left, right = mid - half, mid + half
    else:
        mid = (bottom + top) / 2
        half = (right - left) / aspect / 2
        bottom, top = mid - half, mid + half
    return left, bottom, right, top


def project(lon, lat, bounds, size=MAP_SIZE):
    x, y = mercator(lon, lat)
    left, bottom, right, top = bounds
    return ((x - left) / (right - left) * size[0],
            (top - y) / (top - bottom) * size[1])


def get_layer_png(layer, stamp, bounds):
    """GeoMet supports exactly one WMS layer per GetMap request."""
    data = fetch({
        "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap",
        "LAYERS": layer,
        "STYLES": "", "CRS": "EPSG:3857",
        "BBOX": ",".join(f"{x:.3f}" for x in bounds),
        "WIDTH": MAP_SIZE[0], "HEIGHT": MAP_SIZE[1],
        "FORMAT": "image/png", "TRANSPARENT": "TRUE",
        "TIME": utc_text(stamp),
    }, "image/png")
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        # WMS exceptions may be returned with HTTP 200 and an XML body.
        try:
            root = ET.fromstring(data)
            messages = []
            for node in root.iter():
                if node.tag.split("}")[-1] in ("ServiceException", "ExceptionText"):
                    code = node.get("code", "")
                    message = " ".join(" ".join(node.itertext()).split())
                    messages.append(f"{code}: {message}" if code else message)
            detail = "; ".join(messages) if messages else data[:1500].decode("utf-8", "replace")
        except ET.ParseError:
            detail = data[:1500].decode("utf-8", "replace")
        raise ValueError(f"{layer}: GeoMet returned no PNG: {detail}")
    with Image.open(BytesIO(data)) as image:
        if image.size != MAP_SIZE:
            raise ValueError(f"{layer}: Unexpected radar image size {image.size}")
        return image.convert("RGBA")


def get_png(stamp, bounds):
    """Fetch each documented layer separately and composite matching times."""
    radar = get_layer_png(RADAR, stamp, bounds)
    coverage = get_layer_png(COVERAGE, stamp, bounds)
    return Image.alpha_composite(radar, coverage)


def font(size, bold=False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    try:
        return ImageFont.truetype(name, size)
    except OSError:
        return ImageFont.load_default(size=size)


def polygons(geometry):
    if geometry["type"] == "Polygon":
        yield geometry["coordinates"]
    elif geometry["type"] == "MultiPolygon":
        yield from geometry["coordinates"]


def lines(geometry):
    if geometry["type"] == "LineString":
        yield geometry["coordinates"]
    elif geometry["type"] == "MultiLineString":
        yield from geometry["coordinates"]


def touches(points, size=MAP_SIZE):
    if not points:
        return False
    xs, ys = zip(*points)
    return (max(xs) >= 0 and min(xs) <= size[0]
            and max(ys) >= 0 and min(ys) <= size[1])


def load_basemap():
    for path in (ROOT / "basemap.json",):
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    raise FileNotFoundError("Place this file in METARMap/v2 beside basemap.json")


def map_layers(bounds):
    """Reuse the project's Natural Earth land, lakes and boundary geometry."""
    data = load_basemap()
    base = Image.new("RGBA", MAP_SIZE, WATER)
    draw = ImageDraw.Draw(base)
    for key, fill, hole in (("land", LAND, WATER), ("lakes", WATER, LAND)):
        for geometry in data[key]:
            for polygon in polygons(geometry):
                for i, ring in enumerate(polygon):
                    points = [project(*point[:2], bounds) for point in ring]
                    if touches(points):
                        draw.polygon(points, fill=fill if i == 0 else hole)
    overlay = Image.new("RGBA", MAP_SIZE)
    draw = ImageDraw.Draw(overlay)
    for key, color in (("regions", "#82969e"), ("borders", "#dde5e8")):
        for geometry in data[key]:
            for line in lines(geometry):
                points = [project(*point[:2], bounds) for point in line]
                if len(points) >= 2 and touches(points):
                    draw.line(points, fill=color, width=1)
    # A small set of approximate regional city centers, only for orientation.
    for label, lon, lat in CITIES:
        x, y = project(lon, lat, bounds)
        if not (4 < x < MAP_SIZE[0] - 4 and 6 < y < MAP_SIZE[1] - 6):
            continue
        text_x = x + 5
        f = font(10, True)
        if text_x + draw.textlength(label, font=f) > MAP_SIZE[0] - 2:
            text_x = x - 5 - draw.textlength(label, font=f)
        draw.ellipse((x-2, y-2, x+2, y+2), fill=WHITE, outline=BG)
        draw.text((text_x, y-6), label, font=f, fill=WHITE,
                  stroke_width=1, stroke_fill=BG)
    return base, overlay


@dataclass(frozen=True)
class RadarFrame:
    stamp: datetime
    image: Image.Image
    web_png: bytes = b""


def geographic_bounds(bounds):
    """Convert the actual requested Mercator rectangle to geographic degrees."""
    left, bottom, right, top = bounds
    r = 6378137.0
    lat = lambda y: math.degrees(math.atan(math.sinh(y / r)))
    return (math.degrees(left / r), lat(bottom), math.degrees(right / r), lat(top))


def geographic_png(radar, bounds):
    """Reproject transparent Mercator pixels onto the browser's linear lat/lon grid.

    Nearest-neighbor sampling preserves the provider's discrete colors and alpha.
    Longitude is already linear in Web Mercator, so only rows need remapping.
    """
    width, height = radar.size
    _, south, _, north = geographic_bounds(bounds)
    _, bottom, _, top = bounds
    result = Image.new("RGBA", (width, height))
    for row in range(height):
        latitude = north - (north - south) * (row + .5) / height
        sy = min(height-1, max(0, int((top-mercator(0, latitude)[1]) /
                                     (top-bottom)*height)))
        result.paste(radar.crop((0, sy, width, sy+1)), (0, row))
    out = BytesIO()
    result.save(out, format="PNG")
    return out.getvalue()


def compose_map(base, overlay, radar):
    return Image.alpha_composite(Image.alpha_composite(base, radar), overlay).convert("RGB")


def page(frame, newest, issue="", demo=False, now=None, title="REGIONAL RADAR"):
    now = now or utc_now()
    im = Image.new("RGB", DISPLAY_SIZE, BG)
    d = ImageDraw.Draw(im)
    d.text((8, 6), title, fill=WHITE, font=font(20, True))
    if frame is None:
        d.text((8, 33), "MSC GeoMet / ECCC", fill=MUTED, font=font(11))
        d.text((240, 138), "RADAR UNAVAILABLE" if issue else "LOADING RADAR",
               fill=WARN if issue else WHITE, font=font(23, True), anchor="mm")
        d.text((240, 168), "No valid radar image to display", fill=MUTED,
               font=font(15), anchor="mm")
        if issue and len(issue) < 56:
            d.text((240, 191), issue, fill=WARN, font=font(12), anchor="mm")
    else:
        im.paste(frame.image, (0, MAP_Y))
        d.text((8, 30), "Frame " + frame.stamp.strftime("%d %b %H:%M UTC"),
               fill=MUTED, font=font(11))
        if demo:
            label, color = "SYNTHETIC DEMO", WARN
        else:
            age = max(0, int((now - newest).total_seconds() // 60))
            stale = (now - newest).total_seconds() >= STALE_SECONDS
            label = f"{'STALE' if stale else 'Latest'} {age}m"
            color = WARN if stale else WHITE
            if issue:
                label = "UPDATE ISSUE | " + label
                color = WARN
        d.text((472, 31), label, fill=color, font=font(11, True), anchor="rt")
        if demo:
            d.rounded_rectangle((108, 94, 372, 124), radius=5, fill=BG, outline=WARN)
            d.text((240, 109), "NOT ACTUAL WEATHER", fill=WARN,
                   font=font(16, True), anchor="mm")
    d.line((0, 284, 480, 284), fill=LINE)
    d.text((8, 290), "MSC GeoMet / ECCC  •  Radar rate, mm/h (rain scale)",
           fill=WHITE, font=font(12))
    d.text((8, 305), "Supplemental display  •  Not for flight planning",
           fill=MUTED, font=font(11))
    return im


def demo_radar(index):
    """Deliberately synthetic precipitation-shaped marks for layout testing."""
    im = Image.new("RGBA", MAP_SIZE)
    d = ImageDraw.Draw(im)
    x = 110 + index * 9
    for dx, dy, rx, ry, color in (
        (0, 0, 55, 26, "#27834bbb"),
        (35, -15, 67, 28, "#2eaa5acc"),
        (70, -35, 61, 25, "#2eaa5acc"),
        (105, -48, 47, 20, "#239047bb"),
        (40, -12, 31, 13, "#eee64bdc"),
        (73, -35, 25, 11, "#e8c747ee"),
        (76, -35, 11, 5, "#e47936ee"),
    ):
        y = 160 + dy
        d.ellipse((x+dx-rx, y-ry, x+dx+rx, y+ry), fill=color)
    return im


class RadarCache:
    def __init__(self, bounds, base, overlay, limit, demo=False, web=False):
        self.bounds, self.base, self.overlay = bounds, base, overlay
        self.limit, self.demo, self.web = limit, demo, web
        self.frames = ()
        self.issue = ""
        self.lock = threading.Lock()

    def snapshot(self):
        with self.lock:
            return self.frames, self.issue

    def refresh(self, stop):
        if self.demo:
            now = utc_now().replace(second=0, microsecond=0)
            frames = tuple(RadarFrame(
                now - timedelta(minutes=6 * (self.limit - 1 - i)),
                compose_map(self.base, self.overlay, demo_radar(i)),
            ) for i in range(self.limit))
            with self.lock:
                self.frames, self.issue = frames, ""
            return
        try:
            wanted = available_times(self.limit)
            LOG.debug("Advertised radar observations: %s", ", ".join(utc_text(t) for t in wanted))
            old, _ = self.snapshot()
            cached = {f.stamp: f for f in old}
            failures = []
            # Latest first so an update can be shown without downloading history first.
            for stamp in reversed(wanted):
                if stop.is_set():
                    return
                if stamp not in cached:
                    try:
                        radar = get_png(stamp, self.bounds)
                        cached[stamp] = RadarFrame(
                            stamp, compose_map(self.base, self.overlay, radar),
                            geographic_png(radar, self.bounds) if self.web else b"")
                        LOG.debug("Downloaded radar: %s", utc_text(stamp))
                    except Exception as exc:
                        failures.append(stamp)
                        LOG.warning("Radar frame %s failed: %s", utc_text(stamp), exc)
                frames = tuple(sorted(cached.values(), key=lambda f: f.stamp)[-self.limit:])
                with self.lock:
                    self.frames = frames
                    self.issue = "Partial refresh" if failures else ""
                # Avoid hammering a service even on a first cold start.
                if stop.wait(0.25):
                    return
            if not frames:
                raise RuntimeError("No radar frames available")
        except Exception as exc:
            with self.lock:
                self.issue = str(exc)
            LOG.warning("Radar update failed: %s", exc)

    def run(self, stop):
        while not stop.is_set():
            self.refresh(stop)
            if stop.wait(REFRESH_SECONDS):
                break



def configured_region(config):
    """Choose a WMS rectangle from verified metadata or explicit bounds."""
    settings = config["radar"]
    if settings["region"] == "custom":
        return tuple(settings["bounds"])
    locations = []
    for code in set(config["airports"].values()):
        entry = config["station_metadata"].get(code, {})
        loc = entry.get("location")
        if loc is not None and -80 <= loc[0] <= 80:
            locations.append(loc)
    if not locations:
        raise ValueError("Radar auto-fit requires verified airport coordinates; use custom bounds")
    west, east = min(p[1] for p in locations), max(p[1] for p in locations)
    south, north = min(p[0] for p in locations), max(p[0] for p in locations)
    if east - west > 100 or north - south > 45:
        raise ValueError("Radar auto-fit extent is too large; use custom bounds")
    # Keep close-together airports visible at a useful regional scale.
    dx, dy = max(1.0, (east-west)*.07), max(.7, (north-south)*.07)
    return max(-180,west-dx), max(-80,south-dy), min(180,east+dx), min(80,north+dy)


def make_cache(config):
    bounds = map_bounds(configured_region(config))
    base, overlay = map_layers(bounds)
    settings = config["radar"]
    web = settings.get("web_enabled", False)
    count = settings["history_minutes"] // 6 + 1 if (web or settings["animate"]) else 1
    return RadarCache(bounds, base, overlay, count, web=web)


def render(cache, elapsed=0, now=None, error="", animate=True, loop_seconds=None):
    """Render currently cached radar without issuing network requests."""
    frames, issue = cache.snapshot() if cache is not None else ((), error)
    if not frames:
        return page(None, None, issue, now=now)
    # The configured loop duration stays stable when observations are missing.
    # Replay only real available frames, holding the latest for the remaining slots.
    period = loop_seconds if loop_seconds is not None else len(frames)+1
    idx = min(int(max(0,elapsed)) % period, len(frames)-1) if animate else len(frames)-1
    return page(frames[idx], frames[-1].stamp, issue, now=now)


def synthetic_preview(size):
    """A labeled synthetic wizard image; never mistaken for live radar."""
    bounds = map_bounds()
    base, overlay = map_layers(bounds)
    stamp = utc_now()
    image = page(RadarFrame(stamp, compose_map(base, overlay, demo_radar(3))),
                 stamp, demo=True, title="REGIONAL RADAR")
    if size != DISPLAY_SIZE:
        # Preview only: preserve the aspect ratio even for a portrait screen.
        result = Image.new("RGB", size, BG)
        image.thumbnail(size)
        result.paste(image, ((size[0]-image.width)//2,(size[1]-image.height)//2))
        return result
    return image
