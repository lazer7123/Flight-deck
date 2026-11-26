#!/usr/bin/env python3
"""Flight deck local server.

Serves the flight deck page from this folder and adds one endpoint the page uses
when no ADS-B receiver is connected:

    /api/traffic?lat=37.49&lon=-120.85&nm=40   ->  readsb-style {"now", "aircraft": [...], "source"}

Internet sources, tried in order: adsb.lol (open data, ODbL), then OpenSky Network
(anonymous, rate-limited). Browsers can't call these directly (CORS), so this
server fetches them for the page.

On a Pi with a receiver (readsb / dump1090-fa / tar1090), the page's local probe
/data/aircraft.json is answered from the receiver's own aircraft.json, so the
local receiver always wins over the internet feed.

Run:   python3 serve.py            (http://localhost:8765, this computer only)
       python3 serve.py --lan      (also reachable from phones/tablets on your network)
Stdlib only, Python 3.8+.
"""
import json
import math
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8765"))
HOST = "0.0.0.0" if "--lan" in sys.argv else os.environ.get("HOST", "127.0.0.1")
ROOT = os.path.dirname(os.path.abspath(__file__))
PAGE = next((n for n in ("flight-deck.html", "index.html") if os.path.exists(os.path.join(ROOT, n))), "index.html")
ADSBLOL = os.environ.get("ADSBLOL_URL", "https://api.adsb.lol").rstrip("/")
OPENSKY = os.environ.get("OPENSKY_URL", "https://opensky-network.org").rstrip("/")
UA = "flight-deck/1.0 (personal drone preflight tool)"

CATS = {2: "A1", 3: "A2", 4: "A3", 5: "A4", 6: "A5", 7: "A6", 8: "A7", 9: "B1", 10: "B2", 11: "B3", 12: "B4", 14: "B6"}
_lock = threading.Lock()
_cache = {}          # key -> (expires, payload)
_blocked = {}        # source -> retry-after timestamp


LOCAL_FILES = ["/run/readsb/aircraft.json", "/run/dump1090-fa/aircraft.json", "/run/dump1090/aircraft.json",
               "/run/adsbexchange-feed/aircraft.json"]
LOCAL_URLS = ["http://127.0.0.1/tar1090/data/aircraft.json", "http://127.0.0.1/skyaware/data/aircraft.json",
              "http://127.0.0.1:8080/data/aircraft.json"]


def local_aircraft():
    """The receiver's current aircraft.json bytes, or None when no receiver runs on this machine."""
    for f in LOCAL_FILES:
        try:
            if time.time() - os.path.getmtime(f) < 60:
                with open(f, "rb") as fh:
                    return fh.read()
        except OSError:
            pass
    for u in LOCAL_URLS:
        if (urllib.parse.urlparse(u).port or 80) == PORT:
            continue   # never ask ourselves (would recurse)
        try:
            req = urllib.request.Request(u, headers={"X-Flight-Deck-Local": "1"})
            with urllib.request.urlopen(req, timeout=1) as r:
                body = r.read()
            json.loads(body)
            return body
        except Exception:
            pass
    return None


def _get(url, timeout=5):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _adsblol(lat, lon, nm):
    j = _get(f"{ADSBLOL}/v2/point/{lat}/{lon}/{nm}")
    ac = j.get("ac") if isinstance(j, dict) else None
    if not isinstance(ac, list):
        raise ValueError("unexpected adsb.lol response")
    now = j.get("now") or time.time() * 1000
    return {"now": now / 1000 if now > 1e11 else now, "aircraft": ac, "source": "adsb.lol"}


def _opensky(lat, lon, nm):
    dlat = nm / 60
    dlon = dlat / max(0.2, math.cos(math.radians(lat)))
    q = urllib.parse.urlencode({"lamin": lat - dlat, "lamax": lat + dlat, "lomin": lon - dlon, "lomax": lon + dlon, "extended": 1})
    j = _get(f"{OPENSKY}/api/states/all?{q}")
    t = j.get("time") or time.time()
    out = []
    for s in j.get("states") or []:
        if len(s) < 17 or s[5] is None or s[6] is None:
            continue
        a = {"hex": s[0], "flight": (s[1] or "").strip(), "lon": s[5], "lat": s[6], "seen_pos": max(0, time.time() - (s[3] or s[4] or t))}
        if s[8]:
            a["alt_baro"] = "ground"
        elif s[7] is not None:
            a["alt_baro"] = round(s[7] * 3.28084)
        if s[13] is not None:
            a["alt_geom"] = round(s[13] * 3.28084)
        if s[9] is not None:
            a["gs"] = round(s[9] * 1.94384, 1)
        if s[10] is not None:
            a["track"] = s[10]
        if s[11] is not None:
            a["baro_rate"] = round(s[11] * 196.85)
        if len(s) > 17 and s[17] in CATS:
            a["category"] = CATS[s[17]]
        out.append(a)
    return {"now": t, "aircraft": out, "source": "OpenSky"}


# (name, fetcher, seconds to reuse a good answer, seconds to back off after a failure)
SOURCES = [("adsb.lol", _adsblol, 10, 30), ("OpenSky", _opensky, 45, 120)]


def traffic(lat, lon, nm):
    key = (round(lat, 2), round(lon, 2), nm)
    now = time.time()
    errors = []
    for name, fn, ttl, backoff in SOURCES:
        ck = (name,) + key
        with _lock:
            hit = _cache.get(ck)
            if hit and hit[0] > now:
                return hit[1]
            if _blocked.get(name, 0) > now:
                errors.append(f"{name}: backing off")
                continue
        try:
            data = fn(lat, lon, nm)
            with _lock:
                if len(_cache) > 200:   # keep memory bounded
                    for k in [k for k, v in _cache.items() if v[0] <= now]:
                        del _cache[k]
                _cache[ck] = (now + ttl, data)
            return data
        except Exception as e:  # network error, HTTP 4xx/5xx, bad JSON
            with _lock:
                _blocked[name] = now + backoff
            errors.append(f"{name}: {e}")
    raise RuntimeError("; ".join(errors))


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def log_message(self, fmt, *args):
        line = fmt % args
        if ('" 404 ' in line) or ("/api/traffic" in line and '" 200 ' in line):
            return   # quiet: probes for a receiver and routine traffic polls
        super().log_message(fmt, *args)

    def end_headers(self):
        p = urllib.parse.urlparse(self.path).path
        if p.endswith(".html") or p.startswith("/api/") or p.endswith("aircraft.json"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/":
            self.send_response(302)
            self.send_header("Location", "/" + PAGE)
            self.end_headers()
            return
        if u.path in ("/data/aircraft.json", "/tar1090/data/aircraft.json", "/skyaware/data/aircraft.json", "/dump1090-fa/data/aircraft.json") \
                and not os.path.exists(os.path.join(ROOT, u.path.lstrip("/"))):
            body = None if self.headers.get("X-Flight-Deck-Local") else local_aircraft()
            if body is None:
                return self._json(404, {"error": "no local receiver"})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path == "/api/traffic":
            q = urllib.parse.parse_qs(u.query)
            try:
                lat, lon = float(q["lat"][0]), float(q["lon"][0])
                nm = int(min(60, max(5, float(q.get("nm", ["40"])[0]))))
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError
            except (KeyError, ValueError, IndexError):
                return self._json(400, {"error": "lat, lon required"})
            try:
                return self._json(200, traffic(lat, lon, nm))
            except Exception as e:
                return self._json(502, {"error": str(e)})
        return super().do_GET()


if __name__ == "__main__":
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    where = f"http://localhost:{PORT}/" + ("  (and http://<this-computer's-IP>:%d/ on your network)" % PORT if HOST == "0.0.0.0" else "")
    print(f"Flight deck running at {where}\nPress Ctrl+C to stop.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
