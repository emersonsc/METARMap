"""Synthetic weather and station records; no internet in tests."""
import time

class FakeAWC:
    def __init__(self, fail=False):
        self.now=time.time()
        self.fail=fail
        self.calls=[]
    def batches(self,endpoint,ids,size=100,**params):
        self.calls.append((endpoint,set(ids),params))
        if self.fail:
            raise OSError("network unavailable")
        current={
          "KGDW":dict(icaoId="KGDW",obsTime=self.now-300,fltCat="VFR",wspd=18,wgst=26,lat=43.97,lon=-84.47,rawOb="KGDW 221200Z 27018G26KT 10SM CLR",name="Gladwin"),
          "KCAD":dict(icaoId="KCAD",obsTime=self.now-300,fltCat="VFR",wspd=8,lat=44.28,lon=-85.42,name="Cadillac"),
          "CXHA":dict(icaoId="CXHA",obsTime=self.now-400,wspd=20,lat=42.03,lon=-82.90,rawOb="CXHA 221200Z 27020KT",name="Harrow"),
          "KHTL":dict(icaoId="KHTL",obsTime=self.now-100*60,fltCat="IFR",lat=44.36,lon=-84.67,name="Houghton Lake"),
          "KNIL":dict(icaoId="KNIL",obsTime=self.now-180,rawOb="KNIL NIL",lat=44,lon=-84),
        }
        if endpoint=="metar":
            data=current if not params else {"KOLD":dict(icaoId="KOLD",obsTime=self.now-8*3600,fltCat="IFR",lat=44.8,lon=-85.6,rawOb="KOLD 220400Z 1SM OVC002")}
        elif endpoint=="stationinfo":
            data={"KOUT":dict(icaoId="KOUT",lat=45,lon=-84,name="Station offline"),"KLOC":dict(icaoId="KLOC",name="No coordinates")}
        elif endpoint=="airport":
            data={"KARP":dict(icaoId="KARP",lat=42,lon=-85,name="Airport")}
        else:
            raise ValueError(endpoint)
        yield [row for code,row in data.items() if code in ids]
