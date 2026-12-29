"""One local, simulated board using the physical map's renderer and weather store."""
import secrets
import threading
import time

from config import legend_positions
from led import brightness, frame, limit_frame
from weather import WeatherStore, category
from display import preview_selection, page_image
from radar_service import RadarService
from aircraft import AircraftService

class BoardView:
    """Read-only view using a supplied weather store and radar worker."""
    def __init__(self, config, store, radar, locations=None, entries=None, *, presence=None, aircraft=None):
        self.id = secrets.token_hex(8)
        self.config = config
        self.store, self.radar = store, radar
        self.presence = presence
        self.aircraft = aircraft
        self.started = time.monotonic()
        metadata = config.get("station_metadata", {})
        self.locations = locations if locations is not None else {
            code: entry.get("location") for code, entry in metadata.items()}
        self.entries = entries if entries is not None else metadata

    def snapshot(self):
        c = self.config
        now, mono = time.time(), time.monotonic()
        reports = self.store.snapshot()
        level = brightness(c, now)
        presence_factor = self.presence.led_factor(c, mono) if self.presence is not None else 1.0
        # Compute animation states using the same functions as physical output.
        phases = [(0,0), (1,0), (1,.25), (2,0)]
        raw_frames, limited_frames, amps, scales = [], [], [], []
        for phase, elapsed in phases:
            raw = frame(c,reports,now,phase,elapsed)
            limited, estimated, scale = limit_frame(raw,c,level,presence_factor)
            raw_frames.append(raw)
            limited_frames.append(limited)
            amps.append(estimated)
            scales.append(scale)
        # New reports may supply coordinates which were missing during preflight.
        from preflight import coordinates
        locations = dict(self.locations)
        for code, obs in reports.items():
            location = coordinates(obs.latitude, obs.longitude)
            if location:
                locations[code] = location
        stations = {}
        for code in dict.fromkeys(c["airports"].values()):
            obs = reports.get(code)
            stations[code] = {"name":obs.name if obs else self.entries.get(code, {}).get("name", code),
                              "category":category(obs,now,c["weather"]),
                              "observed_at":obs.epoch if obs else None,
                              "raw":obs.raw if obs else "",
                              "direction":obs.direction if obs else None,"wind":obs.wind if obs else None,"gust":obs.gust if obs else None,
                              "thunder":bool(obs and obs.thunder),
                              "location":locations.get(code)}
        phase_seconds = c["weather"]["phase_seconds"]
        return {"id":self.id,"stations":stations,"airports":c["airports"],"legend":legend_positions(c),
                "colors":c["colors"],"count":c["hardware"]["led_count"],
                "raw_frames":raw_frames,"frames":limited_frames,"amps":amps,"scales":scales,
                "level":level,"presence_dimmed":presence_factor < 1,"phase_seconds":phase_seconds,
                "cycle_offset":mono%(3*phase_seconds),"weather":self.store.status(),
                "display_type":c["display"]["type"],"display_interval":c["display"]["interval"],
                "now":now,"radar":self.radar.metadata(),
                "aircraft":self.aircraft.snapshot() if self.aircraft else {"enabled":False}}

    def screen(self):
        from config import DISPLAYS
        c = self.config
        d = c["display"]
        if d["type"] == "none":
            raise ValueError("No screen configured")
        reports = self.store.snapshot()
        now = time.time()
        codes = d["airports"] or list(dict.fromkeys(
            c["airports"][p] for p in sorted(c["airports"],key=int))) or ["MAP"]
        size = tuple(DISPLAYS[d["type"]]["size"])
        if d["rotation"] in (90,270):
            size = size[::-1]
        mode, code, page, elapsed = preview_selection(c, codes, time.monotonic()-self.started)
        if d["type"]=="st7796":
            from tft_pages import tft_page
            if mode == "radar":
                from config import radar_loop_seconds
                from radar import render
                return render(self.radar.cache, elapsed,
                              error=self.radar.error, animate=c["radar"]["animate"],
                              loop_seconds=radar_loop_seconds(c))
            return tft_page(size,c,code,reports,now,mode,page)
        return page_image(size,d["type"]=="ssd1351",c,code,reports.get(code),now,mode=="raw",page)

    
class VirtualBoard(BoardView):
    """Desktop-only simulator: owns its own weather and radar workers."""
    def __init__(self, config, checked, state_dir=None):
        store = WeatherStore()
        store.update(checked.observations, checked.report["checked_at"])
        self.stop_event = threading.Event()
        radar = RadarService(config, self.stop_event)
        aircraft = AircraftService(config, self.stop_event, state_dir=state_dir)
        super().__init__(config, store, radar, dict(checked.locations),
                         {e["code"]:e for e in checked.report["entries"]}, aircraft=aircraft)
        self.thread = threading.Thread(target=self._poll, daemon=True, name="virtual-weather")
        self.thread.start()

    def _poll(self):
        period = self.config["weather"]["refresh_seconds"]
        if not self.stop_event.wait(period):
            self.store.run(set(self.config["airports"].values()), period, self.stop_event)

    def stop(self):
        self.stop_event.set()
