"""Runtime-owned radar worker shared by the TFT and read-only browser views."""
import logging
import secrets
import threading

LOG = logging.getLogger(__name__)


class RadarService:
    def __init__(self, config, stop, *, physical=True, web=True):
        d, r = config["display"], config.get("radar", {})
        self.web_enabled = bool(web and r.get("web_enabled"))
        self.cache, self.error = None, ""
        self.generation = secrets.token_hex(8)
        if not (self.web_enabled or (physical and r.get("enabled")
                                    and d["mode"] in ("rotate", "radar"))):
            return
        try:
            from radar import make_cache
            self.cache = make_cache(config)
            self.thread = threading.Thread(target=self.cache.run, args=(stop,),
                                           name="radar", daemon=True)
            self.thread.start()
        except Exception as exc:
            self.error = str(exc)
            LOG.warning("Radar unavailable; weather and LEDs continue: %s", exc)

    def metadata(self):
        """Only public imagery metadata, never upstream error messages or config."""
        if not self.web_enabled:
            return {"enabled": False}
        result = {"enabled": True, "generation": self.generation,
                  "frames": [], "bounds": None, "state": "unavailable",
                  "stale_seconds": 1200}
        if self.cache is not None:
            from radar import geographic_bounds, STALE_SECONDS
            frames, issue = self.cache.snapshot()
            result.update(bounds=geographic_bounds(self.cache.bounds),
                          frames=[int(f.stamp.timestamp()) for f in frames if f.web_png],
                          state="update issue" if issue else "ready" if frames else "loading",
                          stale_seconds=STALE_SECONDS)
        return result

    def image(self, generation, stamp):
        """Serve existing cache bytes only; requests cannot trigger upstream fetches."""
        if not self.web_enabled or self.cache is None or generation != self.generation:
            return None
        if type(stamp) is not int:
            return None
        frames, _ = self.cache.snapshot()
        return next((f.web_png for f in frames if int(f.stamp.timestamp()) == stamp
                     and f.web_png), None)
