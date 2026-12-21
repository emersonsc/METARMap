"""High-resolution Pillow pages shared by the real TFT and the offline preview."""
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from weather import category

BG = "#101820"
PANEL = "#1c2934"
LINE = "#314352"
TEXT = "#f1f5f8"
MUTED = "#b3c4cf"
STATES = ("VFR", "MVFR", "IFR", "LIFR", "PARTIAL", "STALE", "UNKNOWN")
LABELS = {"PARTIAL": "Partial", "STALE": "Stale", "UNKNOWN": "No data"}


@lru_cache(maxsize=32)
def font(px, bold=False):
    from PIL import ImageFont
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    paths = [Path("/usr/share/fonts/truetype/dejavu") / name, Path(name)]
    for path in paths:
        try:
            return ImageFont.truetype(str(path), px)
        except OSError:
            pass
    return ImageFont.load_default(size=px)


def fit(draw, string, width, px, bold=False, minimum=None):
    string = str(string)
    for size in range(px, (minimum or px) - 1, -1):
        f = font(size, bold)
        if draw.textlength(string, font=f) <= width:
            return string, f
    f = font(minimum or px, bold)
    while string and draw.textlength(string + "…", font=f) > width:
        string = string[:-1]
    return string + "…", f


def put(draw, x, y, value, width, px, color=TEXT, bold=False, minimum=None):
    text, f = fit(draw, value, width, px, bold, minimum)
    draw.text((x, y), text, font=f, fill=color, anchor="lt")


def box(draw, bounds, fill=PANEL):
    draw.rounded_rectangle(bounds, radius=7, fill=fill)


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%d %b %H:%MZ")


def weather_values(obs):
    dash = "—"
    if obs is None:
        return [(name, dash, "") for name in ("WIND", "VISIBILITY", "CEILING", "TEMPERATURE", "DEW POINT", "PRESSURE")]
    wind = dash if obs.wind is None else f"{obs.direction}° {obs.wind:g} kt" if obs.direction.isdigit() else f"{obs.direction} {obs.wind:g} kt"
    gust = f"Gust {obs.gust:g} kt" if obs.gust is not None else ""
    vis = obs.visibility + " SM" if obs.visibility not in ("—", "", "M", "////") else dash
    layers = [base for cover, base in obs.clouds if cover in ("BKN", "OVC", "VV")]
    known = bool(layers) and all(base is not None for base in layers)
    ceiling = f"{min(layers):,.0f} ft" if known else dash
    sky = "Ceiling unavailable" if layers and not known else "No ceiling reported" if not layers and obs.clouds else ""
    temp = lambda x: (f"{x:g}°C", f"{x*9/5+32:.0f}°F") if x is not None else (dash, "")
    t, tf = temp(obs.temperature)
    d, df = temp(obs.dewpoint)
    pressure = f"{obs.altimeter_inhg:.2f} inHg" if obs.altimeter_inhg is not None else (
        f"{obs.sea_level_hpa:g} hPa" if obs.sea_level_hpa is not None else dash)
    return [("WIND", wind, gust), ("VISIBILITY", vis, ""), ("CEILING", ceiling, sky),
            ("TEMPERATURE", t, tf), ("DEW POINT", d, df), ("PRESSURE", pressure,
             "Sea level" if obs.altimeter_inhg is None and obs.sea_level_hpa is not None else "")]


def alerts(config, reports, now):
    """Return current alerts; do not promote partial data to a flight category."""
    w = config["weather"]
    result = []
    for code, obs in reports.items():
        if category(obs, now, w) in ("STALE", "UNKNOWN"):
            continue
        peak = max(obs.wind or 0, obs.gust or 0)
        if obs.thunder and w["thunder_animation"]:
            result.append((0, code, "Thunder / lightning", "THUNDER"))
        if w["wind_animation"] and peak >= w["high_wind_knots"]:
            result.append((1, code, f"High wind {peak:g} kt", "HIGH_WIND"))
        elif w["wind_animation"] and (peak >= w["wind_knots"] or (w["gust_always"] and obs.gust)):
            result.append((2, code, f"Wind {peak:g} kt", category(obs, now, w)))
    return sorted(result)


def _header(draw, size, heading, sub):
    w, _ = size
    put(draw, 12, 10, heading, w-24, 27, bold=True, minimum=22)
    put(draw, 12, 43, sub, w-24, 14, MUTED)
    draw.line((12, 65, w-12, 65), fill=LINE)


def _footer(draw, size, value):
    w,h = size
    draw.line((12, h-31, w-12, h-31), fill=LINE)
    put(draw, 12, h-23, value, w-24, 13, MUTED)


def _flight_header(draw, size, config, code, obs, state):
    w,_ = size
    label = LABELS.get(state, state)
    put(draw, 12, 8, code, w-138, 37, bold=True, minimum=30)
    color = tuple(config["colors"][state])
    box(draw, (w-119, 12, w-12, 42))
    draw.ellipse((w-109, 22, w-98, 33), fill=color, outline=TEXT)
    put(draw, w-91, 20, label, 72, 16, bold=True, minimum=13)
    put(draw, 12, 53, obs.name if obs else "No recent observation", w-24, 15, MUTED)
    draw.line((12, 73, w-12, 73), fill=LINE)


def flight_page(draw, size, config, reports, now, code, raw=False, page=0):
    w,h = size
    obs = reports.get(code)
    state = category(obs, now, config["weather"])
    _flight_header(draw, size, config, code, obs, state)
    if obs is None or state == "UNKNOWN":
        put(draw, 14, 97, "No usable current METAR", w-28, 24, bold=True, minimum=17)
        _footer(draw, size, "Last report: " + stamp(obs.epoch) if obs else "Awaiting weather data")
        return
    age = max(0, int((now-obs.epoch)/60))
    observed = f"OBS {stamp(obs.epoch)} · {age} min old"
    if raw:
        put(draw, 12, 84, "RAW METAR", w-24, 15, MUTED, bold=True)
        f = font(19)
        lines = []
        current = ""
        for token in (obs.raw or "Raw report unavailable").split():
            candidate = (current + " " + token).strip()
            if current and draw.textlength(candidate, font=f) > w-28:
                lines.append(current); current = token
            else:
                current = candidate
            while draw.textlength(current, font=f) > w-28:
                cut = len(current)-1
                while cut > 1 and draw.textlength(current[:cut], font=f) > w-28:
                    cut -= 1
                lines.append(current[:cut]); current = current[cut:]
        if current: lines.append(current)
        capacity = max(1, (h-145)//26)
        pages = max(1, (len(lines)+capacity-1)//capacity)
        index = page%pages
        for i, line in enumerate(lines[index*capacity:(index+1)*capacity]):
            put(draw, 14, 111+i*26, line, w-28, 19)
        _footer(draw, size, f"{observed} · {index+1}/{pages}")
        return
    cols = 3 if w>h else 2
    rows = 6//cols
    gap = 7
    cw = (w-24-(cols-1)*gap)//cols
    ch = (h-153-(rows-1)*gap)//rows
    for index, (label,value,note) in enumerate(weather_values(obs)):
        x = 12+(index%cols)*(cw+gap)
        y = 83+(index//cols)*(ch+gap)
        box(draw,(x,y,x+cw,y+ch))
        put(draw,x+8,y+8,label,cw-16,13,MUTED,bold=True,minimum=11)
        put(draw,x+8,y+28,value,cw-16,23,bold=True,minimum=15)
        if note:
            put(draw,x+8,y+ch-18,note,cw-16,13,MUTED,minimum=11)
    my_alerts = [a for a in alerts(config,{code:obs},now)]
    condition = " · ".join(a[2] for a in my_alerts) or obs.weather or (
        "PARTIAL — flight category unavailable" if state == "PARTIAL" else
        "STALE — last reported conditions" if state == "STALE" else "No configured weather alerts")
    put(draw,12,h-57,condition,w-24,15,"#ffd56e" if my_alerts or state=="STALE" else MUTED,bold=bool(my_alerts),minimum=12)
    _footer(draw,size,observed)


def mapped_reports(config,reports):
    # Count distinct station IDs, not duplicated physical LEDs.
    return {code: reports.get(code) for code in dict.fromkeys(config["airports"].values())}


def regional_page(draw,size,config,reports,now):
    w,h=size
    stations=mapped_reports(config,reports)
    counts=Counter(category(obs,now,config["weather"]) for obs in stations.values())
    _header(draw,size,"REGIONAL WEATHER",f"{len(stations)} mapped stations")
    row_h=(h-105)//len(STATES)
    for index,state in enumerate(STATES):
        y=72+index*row_h
        color=tuple(config["colors"][state])
        draw.ellipse((14,y+6,26,y+18),fill=color,outline=TEXT)
        put(draw,34,y+4,LABELS.get(state,state),100,17)
        count=counts[state]
        x=136; end=w-61
        draw.rounded_rectangle((x,y+8,end,y+18),radius=4,fill=LINE)
        if count:
            finish=x+max(3,int((end-x)*count/max(1,len(stations))))
            draw.rounded_rectangle((x,y+8,finish,y+18),radius=3,fill=color)
        put(draw,w-48,y+3,count,40,18,bold=True)
    _footer(draw,size,"Current METAR categories")


def alert_page(draw,size,config,reports,now,page):
    w,h=size
    items=alerts(config,mapped_reports(config,reports),now)
    _header(draw,size,"WEATHER ALERTS",f"{len(items)} configured active alerts")
    if not items:
        put(draw,12,100,"No active weather alerts",w-24,22,bold=True,minimum=16)
    else:
        row_h=36
        capacity=max(1,(h-106)//row_h)
        pages=(len(items)+capacity-1)//capacity
        for i,(_,code,label,key) in enumerate(items[(page%pages)*capacity:(page%pages+1)*capacity]):
            y=77+i*row_h
            box(draw,(12,y,w-12,y+31))
            color=tuple(config["colors"].get(key,config["colors"]["VFR"]))
            draw.ellipse((20,y+10,31,y+21),fill=color,outline=TEXT)
            put(draw,40,y+7,code,70,17,bold=True)
            put(draw,118,y+8,label,w-142,16,minimum=13)
    footer = "Reported METAR alerts · Not live detection" if w>h else "Reported alerts · Not live detection"
    if items and pages > 1:
        footer = f"METAR alerts · {page%pages+1}/{pages} · Not live"
    _footer(draw,size,footer)


def status_page(draw,size,config,reports,now):
    w,h=size
    selected=mapped_reports(config,reports)
    usable=sum(category(o,now,config["weather"]) not in ("UNKNOWN","STALE") for o in selected.values())
    newest=max((o.epoch for o in selected.values() if o is not None),default=None)
    _header(draw,size,"METARMAP STATUS","Local weather snapshot")
    rows=[("Airports",str(len(selected))),("Usable reports",str(usable)),
          ("Last observation",stamp(newest) if newest else "None"),
          ("Weather refresh",f'{config["weather"]["refresh_seconds"]} s'),
          ("Screen",f"{w} × {h} ST7796")]
    rh=(h-107)//len(rows)
    for i,(label,value) in enumerate(rows):
        y=76+i*rh
        put(draw,12,y+4,label,w//2-18,15,MUTED,minimum=12)
        put(draw,w//2,y+2,value,w//2-12,18,bold=True,minimum=12)
        draw.line((12,y+rh-3,w-12,y+rh-3),fill=LINE)
    _footer(draw,size,"Supplemental · Not for navigation")


def tft_page(size,config,code,reports,now,mode="decoded",page=0):
    from PIL import Image,ImageDraw
    if size not in ((480,320),(320,480)):
        raise ValueError("Expected a 320×480 TFT orientation")
    image=Image.new("RGB",size,BG)
    draw=ImageDraw.Draw(image)
    if mode == "summary":
        regional_page(draw,size,config,reports,now)
    elif mode == "alerts":
        alert_page(draw,size,config,reports,now,page)
    elif mode == "status":
        status_page(draw,size,config,reports,now)
    elif mode in ("decoded","raw"):
        flight_page(draw,size,config,reports,now,code,mode=="raw",page)
    else:
        raise ValueError("Unknown TFT page")
    return image
