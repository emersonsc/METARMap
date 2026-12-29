"""Render actual ST7796 pages without the Pi, GPIO, or Internet.

Every fixture is deliberately synthetic. Never use preview data for aviation.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import time

from config import defaults, load, TFT_MODES
from tft_pages import tft_page
from weather import parse

SAMPLE_CODES = ["KGDW", "KHTL", "KCAD", "CXHA", "KAPN", "KCIU", "KBTL", "CYZE"]


def sample_snapshot(now):
    rows = [
        dict(icaoId="KGDW", name="Gladwin Zettel Memorial Airport, MI", fltCat="VFR", wdir=270,
             wspd=12, wgst=18, visib=10, temp=6, dewp=-4, altim=1016.6,
             clouds=[{"cover":"SCT","base":5500}],
             rawOb="METAR KGDW 211855Z 27012G18KT 10SM SCT055 06/M04 A3002 RMK AO2"),
        dict(icaoId="KHTL",name="Roscommon County Airport, MI",fltCat="MVFR",wdir=310,wspd=9,
             visib=4,temp=1,dewp=0,altim=1013.2,clouds=[{"cover":"BKN","base":2200}],
             rawOb="METAR KHTL 211855Z 31009KT 4SM BKN022 01/00 A2992"),
        dict(icaoId="KCAD",name="Wexford County Airport, MI",fltCat="IFR",wdir=120,wspd=8,
             visib=1.5,temp=4,dewp=3,clouds=[{"cover":"OVC","base":700}],
             rawOb="METAR KCAD 211855Z 12008KT 1 1/2SM OVC007 04/03"),
        dict(icaoId="CXHA",name="Harrow, Ontario",wdir=240,wspd=11,wgst=17,temp=9,dewp=0,slp=1016.1,
             rawOb="METAR CXHA 211855Z AUTO 24011G17KT 09/00 RMK SLP161"),
        dict(icaoId="KAPN",name="Alpena County Regional Airport, MI",fltCat="LIFR",wdir=280,wspd=25,
             wgst=36,visib=.5,clouds=[{"cover":"OVC","base":300}],wxString="TSRA",
             rawOb="METAR KAPN 211855Z 28025G36KT 1/2SM TSRA OVC003"),
        dict(icaoId="KCIU",name="Chippewa County International Airport, MI",fltCat="VFR",wdir=250,wspd=7,
             visib=10,clouds=[{"cover":"CLR"}],rawOb="METAR KCIU 211655Z 25007KT 10SM CLR",
             obsTime=now-100*60),
        dict(icaoId="KBTL",name="Battle Creek Executive Airport, MI",fltCat="VFR",wdir=270,wspd=6,
             visib="10+",temp=6,dewp=-4,altim=1016.0,clouds=[{"cover":"CLR"}],
             rawOb="METAR KBTL 211855Z 27006KT 10SM CLR 06/M04 A3000"),
    ]
    for row in rows:
        row.setdefault("obsTime", now-8*60)
        stamp = datetime.fromtimestamp(row["obsTime"], timezone.utc).strftime("%d%H%MZ")
        row["rawOb"] = row["rawOb"].replace("211855Z", stamp).replace("211655Z", stamp)
    return parse(rows,set(SAMPLE_CODES))


def sample_page(config, mode="decoded", code="KGDW", now=None):
    now = time.time() if now is None else now
    # The demo uses synthetic stations, not actual assignments or weather.
    c = {**config, "airports": {str(i):code for i,code in enumerate(SAMPLE_CODES,1)}}
    size=(480,320) if c["display"]["rotation"] in (90,270) else (320,480)
    if mode == "radar":
        from radar import synthetic_preview
        return synthetic_preview(size)
    return tft_page(size,c,code,sample_snapshot(now),now,mode)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",type=Path)
    parser.add_argument("--output",type=Path,default=Path("display-preview.png"))
    parser.add_argument("--page",choices=(*TFT_MODES,"all"),default="decoded")
    parser.add_argument("--airport",choices=SAMPLE_CODES,default="KGDW")
    parser.add_argument("--rotation",type=int,choices=(0,90,180,270),default=90)
    args=parser.parse_args()
    config=load(args.config) if args.config else defaults()
    config["display"]["rotation"]=args.rotation
    if args.page=="all":
        args.output.mkdir(parents=True,exist_ok=True)
        for mode in TFT_MODES:
            path=args.output / f"{mode}.png"
            sample_page(config,mode,args.airport).save(path)
            print(f"Synthetic preview: {path}")
    else:
        sample_page(config,args.page,args.airport).save(args.output)
        print(f"Synthetic preview: {args.output}")


if __name__=="__main__":
    main()
