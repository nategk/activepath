"""Route engine: geocoding, BRouter routing, surface/infra analysis, OSM names + stops, GPX, storage.
No secrets here. All network calls are to public, keyless services (US Census geocoder, Photon, Nominatim, Overpass)."""
import os, re, json, math, time, secrets, sqlite3, urllib.request, urllib.parse, threading
from xml.sax.saxutils import escape

BROUTER = os.environ.get("ACTIVEPATH_BROUTER", "http://127.0.0.1:17777")
DATA = os.path.expanduser(os.environ.get("ACTIVEPATH_DATA", "~/.local/share/activepath"))
SEGMENTS = os.path.join(DATA, "segments")
RDIR = os.path.join(DATA, "r")
UA = "activepath/1.0 (self-hosted bike route planner)"
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]
PROFILES = {"path": "path", "quiet": "quiet", "gravel": "gravel", "road": "road", "mtb": "mtb"}
PROFILE_LABEL = {"path": "Max bike path", "quiet": "Quiet streets", "gravel": "Gravel", "road": "Road", "mtb": "Mountain bike"}
DEFAULT_MPH = {"path": 13.0, "quiet": 13.0, "gravel": 12.0, "road": 16.0, "mtb": 9.0}
REGIONS = {  # name -> (lat, lon) used to bias geocoding
    "tucson": (32.2226, -110.9747), "nyc": (40.7128, -74.0060), "la": (34.0522, -118.2437), "milwaukee": (43.0389, -87.9065)}
M_PER_MI, FT_PER_M = 1609.344, 3.28084
os.makedirs(RDIR, exist_ok=True)

class ToolError(Exception): pass

# ---------------------------------------------------------------- http helpers
def _get(url, timeout=20, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r: return r.read()
def _json(url, timeout=20, data=None): return json.loads(_get(url, timeout, data))

_nom_lock = threading.Lock(); _nom_last = [0.0]
def _nominatim(q, near=None):
    with _nom_lock:  # public policy: max 1 request/second
        wait = 1.1 - (time.time() - _nom_last[0])
        if wait > 0: time.sleep(wait)
        p = {"format": "jsonv2", "limit": 5, "q": q}
        if near: p["viewbox"] = f"{near[1]-0.5},{near[0]+0.5},{near[1]+0.5},{near[0]-0.5}"
        try: res = _json("https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(p))
        finally: _nom_last[0] = time.time()
    return [{"lat": float(r["lat"]), "lon": float(r["lon"]), "label": r["display_name"], "source": "nominatim"} for r in res]

def _census(q):
    p = {"address": q, "benchmark": "Public_AR_Current", "format": "json"}
    d = _json("https://geocoding.geo.census.gov/geocoder/locations/onelineaddress?" + urllib.parse.urlencode(p), 25)
    return [{"lat": m["coordinates"]["y"], "lon": m["coordinates"]["x"], "label": m["matchedAddress"].title(), "source": "census"}
            for m in d["result"]["addressMatches"]]

def _photon(q, near=None):
    p = {"q": q, "limit": 6, "lang": "en"}
    if near: p.update(lat=near[0], lon=near[1], location_bias_scale=0.4, zoom=12)
    d = _json("https://photon.komoot.io/api/?" + urllib.parse.urlencode(p))
    out = []
    for f in d.get("features", []):
        pr = f["properties"]; lon, lat = f["geometry"]["coordinates"]
        parts = [pr.get("name"), " ".join(x for x in [pr.get("housenumber"), pr.get("street")] if x) or None, pr.get("city"), pr.get("state")]
        out.append({"lat": lat, "lon": lon, "label": ", ".join(dict.fromkeys(x for x in parts if x)), "source": "photon",
                    "kind": pr.get("osm_value")})
    return out

def hav(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    x = math.sin((la2-la1)/2)**2 + math.cos(la1)*math.cos(la2)*math.sin((lo2-lo1)/2)**2
    return 2 * 6371008.8 * math.asin(math.sqrt(x))

def region_center(region):
    if not region: return None
    r = REGIONS.get(region.lower().replace(" ", "").replace("newyork", "nyc").replace("losangeles", "la"))
    if not r: raise ToolError(f"Unknown region '{region}'. Known: {', '.join(REGIONS)}.")
    return r

COORD = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
def geocode(q, near=None):
    """Return candidate list, best first. near = (lat, lon) bias."""
    m = COORD.match(q)
    if m: return [{"lat": float(m.group(1)), "lon": float(m.group(2)), "label": q.strip(), "source": "coordinates"}]
    cands, errs = [], []
    looks_address = bool(re.match(r"^\s*\d+[A-Za-z]?\s+\S", q))
    order = [_census, _photon, _nominatim] if looks_address else [_photon, _nominatim]
    for fn in order:
        try:
            res = fn(q) if fn is _census else fn(q, near)
        except Exception as e:
            errs.append(f"{fn.__name__[1:]}: {type(e).__name__}"); continue
        if near: res = [r for r in res if hav(near, (r["lat"], r["lon"])) < 120000] or ([] if fn is not _census else res)
        if res: cands = res; break
    if not cands: raise ToolError(f"Could not find '{q}'." + (f" ({'; '.join(errs)})" if errs else "") + " Try a fuller address, a landmark, or 'lat,lon'.")
    if near: cands.sort(key=lambda r: hav(near, (r["lat"], r["lon"])) if r["source"] != "census" else -1)
    return cands

def tile_for(lat, lon):
    lo = int(math.floor(lon / 5) * 5); la = int(math.floor(lat / 5) * 5)
    return f"{'W' if lo < 0 else 'E'}{abs(lo)}_{'S' if la < 0 else 'N'}{abs(la)}"
def covered(lat, lon): return os.path.exists(os.path.join(SEGMENTS, tile_for(lat, lon) + ".rd5"))
SEG_URL = "https://brouter.de/brouter/segments4/"
_dl_lock = threading.Lock()
def fetch_tile(tile):
    """Download one 5x5 degree BRouter segment (30-200 MB) on demand. Returns False if it doesn't exist (ocean)."""
    if not re.fullmatch(r"[EW]\d{1,3}_[NS]\d{1,2}", tile): raise ToolError("bad tile name")
    dst = os.path.join(SEGMENTS, tile + ".rd5")
    with _dl_lock:
        if os.path.exists(dst): return True
        tmp = dst + ".part"
        try:
            req = urllib.request.Request(SEG_URL + tile + ".rd5", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
                while True:
                    b = r.read(1 << 20)
                    if not b: break
                    f.write(b)
            os.replace(tmp, dst); return True
        except urllib.error.HTTPError as e:
            if e.code == 404: return False
            raise ToolError(f"Could not download map tile {tile} (HTTP {e.code}).")
        except Exception as e:
            raise ToolError(f"Could not download map tile {tile} ({type(e).__name__}).")
        finally:
            if os.path.exists(tmp): os.remove(tmp)
CTX = threading.local()  # per-request flags (e.g. no_download for the public connector)

def ensure_tiles(points):
    """Fetch every tile touched by the waypoints' bounding box (BRouter needs tiles in between, too). Max 12 new tiles per call."""
    la = [p[0] for p in points]; lo = [p[1] for p in points]
    need = sorted({tile_for(a + 0.0, b + 0.0) for a in range(int(math.floor(min(la) - .05)), int(math.floor(max(la) + .05)) + 1)
                   for b in range(int(math.floor(min(lo) - .05)), int(math.floor(max(lo) + .05)) + 1)})
    need = [t for t in need if not os.path.exists(os.path.join(SEGMENTS, t + ".rd5"))]
    if need and getattr(CTX, "no_download", False):
        raise ToolError("That area isn't loaded on this planner yet. Map data is loaded worldwide, so this usually means a place name that couldn't be found. Try a more specific address.")
    if len(need) > 12: raise ToolError(f"Route spans {len(need)} unloaded map tiles; plan shorter legs or add tiles with bin/add-region.")
    got = [t for t in need if fetch_tile(t)]
    return got
def regions_loaded(): return sorted(f[:-4] for f in os.listdir(SEGMENTS) if f.endswith(".rd5")) if os.path.isdir(SEGMENTS) else []

# ---------------------------------------------------------------- classification
UNPAVED = {"unpaved", "gravel", "fine_gravel", "compacted", "dirt", "earth", "ground", "sand", "grass", "pebblestone", "mud",
           "rock", "woodchips", "grass_paver", "gravel;grass"}
PAVED = {"asphalt", "concrete", "paved", "paving_stones", "concrete:plates", "concrete:lanes", "sett", "chipseal", "metal", "wood"}
CATS = ["bike_path", "bike_lane", "quiet_road", "busy_road", "gravel", "trail", "other"]
CAT_LABEL = {"bike_path": "Bike path", "bike_lane": "Road w/ bike lane", "quiet_road": "Quiet road", "busy_road": "Busy road",
             "gravel": "Gravel / dirt road", "trail": "Trail / singletrack", "other": "Sidewalk / other"}
# Active Path palette (Field Kit). Sun red #FF3F3F is reserved for the sun mark and the active route.
CAT_COLOR = {"bike_path": "#999A67", "bike_lane": "#4E4F3D", "quiet_road": "#C19862", "busy_road": "#8C4A2F",
             "gravel": "#B5A27E", "trail": "#6E7048", "other": "#BFB39A"}
QUIET = {"residential", "living_street", "service", "unclassified", "road"}
BUSY = {"primary", "primary_link", "secondary", "secondary_link", "tertiary", "tertiary_link", "trunk", "trunk_link"}

def classify(t):
    hw = t.get("highway", ""); sf = t.get("surface", "")
    unpaved = sf in UNPAVED or (hw == "track" and sf not in PAVED and t.get("tracktype", "grade2") != "grade1")
    if "mtb:scale" in t or (unpaved and hw in ("path", "bridleway", "footway")): return "trail"
    if unpaved: return "gravel"
    if hw == "cycleway" or (hw in ("path", "bridleway", "track", "footway", "pedestrian") and t.get("bicycle") in ("designated", "yes", "permissive")) \
       or (hw == "path" and t.get("bicycle") not in ("no", "dismount")):
        return "bike_path"
    if hw in ("footway", "pedestrian", "steps", "path", "bridleway"): return "other"
    lane = any(t.get(k, "") in ("lane", "track", "shared_lane", "opposite_lane", "opposite_track")
               for k in ("cycleway", "cycleway:both", "cycleway:right", "cycleway:left")) or t.get("bicycle_road") == "yes"
    if hw in BUSY: return "bike_lane" if lane else "busy_road"
    if hw in QUIET or hw == "track": return "bike_lane" if lane else "quiet_road"
    return "bike_lane" if lane else "busy_road"

# ---------------------------------------------------------------- routing
def brouter(points, profile, nogos=None):
    lonlats = "|".join(f"{p[1]:.6f},{p[0]:.6f}" for p in points)
    q = {"lonlats": lonlats, "profile": PROFILES[profile], "alternativeidx": 0, "format": "geojson"}
    if nogos: q["nogos"] = "|".join(nogos)
    url = f"{BROUTER}/brouter?" + urllib.parse.urlencode(q)
    try: raw = _get(url, 130)
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")[:300]
        raise ToolError(f"Routing failed: {msg.strip() or e.code}. A point may be off the road network; try moving it closer to a street or path.")
    except Exception as e: raise ToolError(f"Routing engine unavailable ({type(e).__name__}).")
    try: return json.loads(raw)["features"][0]
    except Exception: raise ToolError("Routing failed: " + raw.decode(errors="replace")[:300])

def route(points, profile, no_repeat=False, reuse_near_m=1200, spacing=110, max_circles=900, avoid=None):
    """Route all points. With no_repeat, route leg by leg and forbid each new leg from re-using earlier legs,
    except within reuse_near_m of the new leg's own start/end (so spurs to the house or a stop still work)."""
    avoid = list(avoid or [])
    if not no_repeat or len(points) < 3: return brouter(points, profile, avoid or None)
    legs, prev = [], []  # prev: sampled (lat, lon) of earlier legs
    for i in range(len(points) - 1):
        a, b = points[i], points[i + 1]
        nog = [f"{lo:.6f},{la:.6f},45" for la, lo in prev if hav((la, lo), a) > reuse_near_m and hav((la, lo), b) > reuse_near_m]
        if len(nog) > max_circles: nog = nog[::len(nog) // max_circles + 1]
        try: f = brouter([a, b], profile, (avoid + nog) or None)
        except ToolError: f = brouter([a, b], profile, avoid or None)  # no way around: allow repeats on this leg
        legs.append(f)
        co = f["geometry"]["coordinates"]; last = None
        for c in co:
            if last is None or hav(last, (c[1], c[0])) >= spacing: prev.append((c[1], c[0])); last = (c[1], c[0])
    coords, msgs = [], None
    for f in legs:
        c = f["geometry"]["coordinates"]; coords += c if not coords else c[1:]
        m = f["properties"].get("messages") or []
        msgs = (m[:1] + m[1:]) if msgs is None else msgs + m[1:]
    pr = {k: str(sum(float(f["properties"].get(k, 0) or 0) for f in legs)) for k in ("track-length", "filtered ascend", "total-time", "cost")}
    pr["messages"] = msgs
    return {"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords}, "properties": pr}

def count_turns(cum, pts, bounds, min_angle=50, arm=25.0):
    """Turns a rider would notice: at each change of way (BRouter message boundary), heading change > min_angle."""
    def at(d):
        lo, hi = 0, len(cum) - 1
        while hi - lo > 1:
            m = (lo + hi) // 2
            if cum[m] < d: lo = m
            else: hi = m
        return pts[hi]
    def brg(p, q):
        y = math.sin(math.radians(q[1] - p[1])) * math.cos(math.radians(q[0]))
        x = math.cos(math.radians(p[0])) * math.sin(math.radians(q[0])) - math.sin(math.radians(p[0])) * math.cos(math.radians(q[0])) * math.cos(math.radians(q[1] - p[1]))
        return math.degrees(math.atan2(y, x))
    n, last = 0, -1e9
    for d in bounds:
        if d - arm <= 0 or d + arm >= cum[-1] or d - last < 40: continue
        a, b, c = at(d - arm), at(d), at(d + arm)
        if abs((brg(b, c) - brg(a, b) + 180) % 360 - 180) >= min_angle: n += 1; last = d
    return n

def analyze(feat):
    co = feat["geometry"]["coordinates"]; pr = feat["properties"]
    pts = [(c[1], c[0], c[2] if len(c) > 2 else None) for c in co]
    cum = [0.0]
    for i in range(1, len(pts)): cum.append(cum[-1] + hav(pts[i-1], pts[i]))
    # elevation gaps: fill forward
    last = next((p[2] for p in pts if p[2] is not None), 0.0)
    ele = []
    for p in pts:
        if p[2] is not None: last = p[2]
        ele.append(last)
    # BRouter message rows -> distance intervals with tags
    msgs = pr.get("messages") or []
    hdr = msgs[0] if msgs else []
    iD, iT = (hdr.index("Distance"), hdr.index("WayTags")) if hdr else (3, 9)
    ivs, d0 = [], 0.0
    for r in msgs[1:]:
        L = float(r[iD]); tags = dict(x.split("=", 1) for x in r[iT].split() if "=" in x)
        if L <= 0: continue
        ivs.append({"a": d0, "b": d0 + L, "cat": classify(tags), "hw": tags.get("highway", ""), "surface": tags.get("surface", "")})
        d0 += L
    total = cum[-1]
    if ivs and d0 > 0:  # rescale message distances to geometry distance
        k = total / d0
        for iv in ivs: iv["a"] *= k; iv["b"] *= k
    else: ivs = [{"a": 0, "b": total, "cat": "other", "hw": "", "surface": ""}]
    return pts, cum, ele, ivs, pr

def smooth_gain(cum, ele, step=50.0, thresh=3.0):
    """Gain/loss on 50 m resampled, hysteresis-filtered elevation."""
    if not cum: return 0, 0, []
    res = []; j = 0; d = 0.0
    while d <= cum[-1]:
        while j < len(cum) - 2 and cum[j+1] < d: j += 1
        a, b = cum[j], cum[j+1] if j + 1 < len(cum) else cum[j]
        t = 0 if b == a else (d - a) / (b - a)
        res.append((d, ele[j] + t * ((ele[j+1] if j + 1 < len(ele) else ele[j]) - ele[j])))
        d += step
    if res[-1][0] < cum[-1]: res.append((cum[-1], ele[-1]))
    gain = loss = 0.0; ref = res[0][1]
    for _, e in res:
        if e - ref >= thresh: gain += e - ref; ref = e
        elif ref - e >= thresh: loss += ref - e; ref = e
    return gain, loss, res

def grades(res, window=200.0):
    """Max sustained grade over ~200 m windows; climbs list (>= 25 m gain)."""
    mx = 0.0; n = max(1, int(window // 50))
    for i in range(len(res) - n):
        dd = res[i+n][0] - res[i][0]
        if dd > 0: mx = max(mx, (res[i+n][1] - res[i][1]) / dd * 100)
    climbs = []; i = 0
    while i < len(res) - 1:
        if res[i+1][1] > res[i][1]:
            j = i; lo = res[i][1]; hi_j = i
            while j < len(res) - 1 and res[j+1][1] >= res[hi_j][1] - 8:
                j += 1
                if res[j][1] > res[hi_j][1]: hi_j = j
            g = res[hi_j][1] - lo
            L = res[hi_j][0] - res[i][0]
            if g >= 25 and L > 0 and (g / L >= 0.02 or g >= 60):
                climbs.append({"start_mi": round(res[i][0] / M_PER_MI, 1), "length_mi": round(L / M_PER_MI, 2),
                               "gain_ft": round(g * FT_PER_M), "avg_grade_pct": round(g / L * 100, 1)})
            i = max(hi_j, i + 1)
        else: i += 1
    return round(mx, 1), climbs

# ---------------------------------------------------------------- OSM enrichment (names + stops), best effort
STOP_RULES = [  # (overpass filter, kind label, max distance m)
    ('["amenity"="drinking_water"]', "Water", 120), ('["amenity"="toilets"]', "Restroom", 150),
    ('["amenity"="bicycle_repair_station"]', "Bike repair stand", 80), ('["shop"="bicycle"]', "Bike shop", 150),
    ('["amenity"="cafe"]', "Cafe", 100), ('["shop"="convenience"]', "Convenience store", 80)]

def _sample(pts, cum, every):
    out, nxt = [], 0.0
    for p, d in zip(pts, cum):
        if d >= nxt: out.append((p[0], p[1], d)); nxt = d + every
    if out[-1][2] != cum[-1]: out.append((pts[-1][0], pts[-1][1], cum[-1]))
    return out

def _overpass_race(q, timeout=70):
    """Send the query to every mirror at once; first valid JSON wins."""
    import concurrent.futures as cf
    data = urllib.parse.urlencode({"data": q}).encode()
    def one(u):
        d = _json(u, timeout, data)
        if "elements" not in d or d.get("remark", "").lower().startswith(("runtime error", "error")): raise ValueError("bad")
        return d["elements"]
    ex = cf.ThreadPoolExecutor(len(OVERPASS))
    futs = [ex.submit(one, u) for u in OVERPASS]
    try:
        for f in cf.as_completed(futs, timeout=timeout + 5):
            try: return f.result()
            except Exception: continue
    except cf.TimeoutError: pass
    finally: ex.shutdown(wait=False, cancel_futures=True)
    return None

def overpass(pts, cum):
    samp = _sample(pts, cum, 150 if cum[-1] < 60000 else 300)
    line = ",".join(f"{a:.5f},{b:.5f}" for a, b, _ in samp)
    la = [p[0] for p in pts]; lo = [p[1] for p in pts]
    bb = f"{min(la)-0.003:.5f},{min(lo)-0.003:.5f},{max(la)+0.003:.5f},{max(lo)+0.003:.5f}"
    q = f'[out:json][timeout:60];(way(around:30,{line})["highway"]["name"];'
    q += ''.join(f"nwr{f}({bb});" for f, _, _ in STOP_RULES)
    q += ');out tags geom qt;'
    return _overpass_race(q)

def bike_network(pts, pad=0.015, max_pts=60000):
    """Dedicated bike paths around the route (for the map's toggleable layer). Returns list of [[lat, lon], ...] or None."""
    la = [p[0] for p in pts]; lo = [p[1] for p in pts]
    bb = f"{min(la)-pad:.4f},{min(lo)-pad:.4f},{max(la)+pad:.4f},{max(lo)+pad:.4f}"
    q = (f'[out:json][timeout:90];(way["highway"="cycleway"]({bb});way["highway"~"^(path|footway|track)$"]["bicycle"="designated"]({bb}););'
         'out geom qt;')
    els = _overpass_race(q, 100)
    if els is None: return None
    lines, n = [], 0
    for e in els:
        g = e.get("geometry") or []
        if len(g) < 2: continue
        line = [[round(x["lat"], 5), round(x["lon"], 5)] for x in g]
        if len(line) > 6: line = line[:1] + line[1:-1:2] + line[-1:]  # light thinning
        lines.append(line); n += len(line)
        if n > max_pts: break
    return lines

def enrich(pts, cum, ivs):
    els = overpass(pts, cum)
    if els is None: return None, None
    lat0 = math.radians(pts[0][0]); kx = 111320 * math.cos(lat0); ky = 110540
    P = lambda la, lo: (lo * kx, la * ky)
    # grid index of named way segments
    G, CELL = {}, 60.0
    for e in els:
        if e.get("type") != "way" or "highway" not in e.get("tags", {}) or "geometry" not in e: continue
        g = [P(n["lat"], n["lon"]) for n in e["geometry"]]
        for a, b in zip(g, g[1:]):
            for cx in range(int(min(a[0], b[0]) // CELL), int(max(a[0], b[0]) // CELL) + 1):
                for cy in range(int(min(a[1], b[1]) // CELL), int(max(a[1], b[1]) // CELL) + 1):
                    G.setdefault((cx, cy), []).append((a, b, e["tags"]))
    def nearest(la, lo, cat):
        x, y = P(la, lo); best = (25.0, None)
        for c in [(int(x // CELL) + i, int(y // CELL) + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]:
            for a, b, t in G.get(c, ()):
                dx, dy = b[0]-a[0], b[1]-a[1]; L2 = dx*dx + dy*dy
                u = 0 if L2 == 0 else max(0, min(1, ((x-a[0])*dx + (y-a[1])*dy) / L2))
                d = math.hypot(x - a[0] - u*dx, y - a[1] - u*dy)
                tc = classify(t)
                if cat == "bike_path" and tc not in ("bike_path", "gravel", "other"): d *= 2.0
                if tc == cat or (cat in ("bike_lane", "quiet_road", "busy_road") and t.get("highway") not in ("cycleway", "path", "footway")): d *= 0.6
                if d < best[0]: best = (d, t.get("name"))
        return best[1]
    # name per interval: majority vote over sample points inside it
    samp = _sample(pts, cum, 40); k = 0
    for iv in ivs:
        votes = {}
        while k < len(samp) and samp[k][2] <= iv["b"]:
            if samp[k][2] >= iv["a"]:
                n = nearest(samp[k][0], samp[k][1], iv["cat"])
                if n: votes[n] = votes.get(n, 0) + 1
            k += 1
        if not votes:  # short interval: probe its midpoint
            mid = (iv["a"] + iv["b"]) / 2; j = min(range(len(cum)), key=lambda i: abs(cum[i] - mid)) if len(cum) < 5000 else 0
            n = nearest(pts[j][0], pts[j][1], iv["cat"]); votes = {n: 1} if n else {}
        iv["name"] = max(votes, key=votes.get) if votes else None
    # stops
    route_xy = [(P(a, b), d) for a, b, d in _sample(pts, cum, 25)]
    stops = []
    for e in els:
        t = e.get("tags", {})
        if e["type"] == "node": la, lo = e["lat"], e["lon"]
        elif "geometry" in e and not ("highway" in t and "name" in t and not any(k in t for k in ("amenity", "shop"))):
            g = e["geometry"]; la = sum(n["lat"] for n in g) / len(g); lo = sum(n["lon"] for n in g) / len(g)
        else: continue
        hit = next(((lbl, dm) for f, lbl, dm in STOP_RULES if t.get(f.split('"')[1]) == f.split('"')[3]), None)
        if not hit: continue
        kind, maxd = hit
        x, y = P(la, lo); dmin, at = min((math.hypot(x - q[0][0], y - q[0][1]), q[1]) for q in route_xy)
        if dmin > maxd: continue
        stops.append({"kind": kind, "name": t.get("name") or kind, "mi": round(at / M_PER_MI, 2), "off_route_m": round(dmin),
                      "lat": round(la, 6), "lon": round(lo, 6), **({"hours": t["opening_hours"]} if "opening_hours" in t else {})})
    stops.sort(key=lambda s: s["mi"])
    kept, last = [], {}
    for s in stops:  # thin: same kind within 0.5 mi -> keep the first
        if s["mi"] - last.get(s["kind"], -9) < 0.5: continue
        last[s["kind"]] = s["mi"]; kept.append(s)
    return True, kept[:40]

def segments(ivs, min_len=150.0):
    """Merge intervals into readable stretches (name + category)."""
    segs = []
    for iv in ivs:
        key = (iv.get("name"), iv["cat"])
        if segs and (segs[-1]["key"] == key or (iv["b"] - iv["a"] < 40)): segs[-1]["b"] = iv["b"]; continue
        segs.append({"key": key, "a": iv["a"], "b": iv["b"]})
    # absorb short pieces into their longer neighbour
    changed = True
    while changed and len(segs) > 1:
        changed = False
        for i, s in enumerate(segs):
            if s["b"] - s["a"] < min_len:
                j = i - 1 if i > 0 and (i == len(segs) - 1 or segs[i-1]["b"] - segs[i-1]["a"] >= segs[i+1]["b"] - segs[i+1]["a"]) else i + 1
                lo, hi = min(i, j), max(i, j)
                keep = segs[j]["key"]; segs[lo] = {"key": keep, "a": segs[lo]["a"], "b": segs[hi]["b"]}; del segs[hi]; changed = True; break
        # re-merge equal neighbours
        k = 0
        while k < len(segs) - 1:
            if segs[k]["key"] == segs[k+1]["key"]: segs[k]["b"] = segs[k+1]["b"]; del segs[k+1]
            else: k += 1
    return [{"from_mi": round(s["a"] / M_PER_MI, 2), "to_mi": round(s["b"] / M_PER_MI, 2), "miles": round((s["b"] - s["a"]) / M_PER_MI, 2),
             "name": s["key"][0] or CAT_LABEL[s["key"][1]], "type": CAT_LABEL[s["key"][1]], "cat": s["key"][1]} for s in segs]

# ---------------------------------------------------------------- build + store
def new_id(): return secrets.token_urlsafe(16)
def _path(rid, fn="route.json"):
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,40}", rid or ""): raise ToolError("Unknown route_id.")
    return os.path.join(RDIR, rid, fn)
def load(rid):
    p = _path(rid)
    if not os.path.exists(p): raise ToolError("Unknown route_id (it may have been deleted).")
    with open(p) as f: return json.load(f)
def save(r, create=True):
    """create=False: only update a route that still exists (background jobs must not resurrect deleted routes)."""
    if not create and not os.path.exists(_path(r["id"])): return
    d = os.path.dirname(_path(r["id"])); os.makedirs(d, exist_ok=True)
    tmp = _path(r["id"], "route.json.tmp")
    with open(tmp, "w") as f: json.dump(r, f, separators=(",", ":"))
    os.replace(tmp, _path(r["id"]))
    for fn in ("preview.png",):
        try: os.remove(_path(r["id"], fn))
        except FileNotFoundError: pass

def resolve_waypoints(wps, region=None):
    if not isinstance(wps, list) or len(wps) < 2: raise ToolError("Give at least two waypoints (start and end).")
    if len(wps) > 25: raise ToolError("At most 25 waypoints.")
    near = region_center(region); out = []
    for w in wps:
        extra = {}
        if isinstance(w, dict):
            kind = str(w.get("kind") or "via").lower()
            if kind not in ("via", "stop", "sight"): raise ToolError("waypoint kind must be via, stop or sight.")
            extra = {"kind": kind, **{k: str(w[k])[:200] for k in ("name", "note", "category") if w.get(k)}}
        if isinstance(w, dict) and "lat" in w and "lon" in w:
            out.append({"lat": float(w["lat"]), "lon": float(w["lon"]), "label": str(w.get("label") or w.get("name") or f'{w["lat"]:.5f},{w["lon"]:.5f}'), "query": None, **extra})
        elif isinstance(w, dict) and isinstance(w.get("query"), str) and w["query"].strip():
            c = geocode(w["query"], near)[0]; out.append({"lat": c["lat"], "lon": c["lon"], "label": c["label"], "query": w["query"], **extra})
        elif isinstance(w, str) and w.strip():
            c = geocode(w, near)[0]; out.append({"lat": c["lat"], "lon": c["lon"], "label": c["label"], "query": w})
        else: raise ToolError("Each waypoint must be a place/address string, {lat, lon, ...} or {query, ...}.")
        near = (out[-1]["lat"], out[-1]["lon"])
    ensure_tiles([(w["lat"], w["lon"]) for w in out])
    for w in out:
        if not covered(w["lat"], w["lon"]):
            raise ToolError(f"No routable map data exists for {w['label']} ({w['lat']:.3f},{w['lon']:.3f}).")
    return out

def _avoid(areas):
    """[{lat, lon, radius_m}] -> BRouter nogo strings (hard avoid circles)."""
    out = []
    for a in areas or []:
        try: la, lo, rad = float(a["lat"]), float(a["lon"]), float(a.get("radius_m", 300))
        except (KeyError, TypeError, ValueError): raise ToolError("Each avoid area needs lat, lon and optional radius_m.")
        if not (-90 <= la <= 90 and -180 <= lo <= 180 and 20 <= rad <= 5000): raise ToolError("avoid: radius_m must be 20-5000 and coordinates valid.")
        out.append(f"{lo:.6f},{la:.6f},{rad:.0f}")
    return out[:50]

def build(waypoints, profile="path", name=None, region=None, round_trip=False, avg_speed_mph=None, osm=True, no_repeat=False, avoid=None):
    profile = (profile or "path").lower().replace("max_bike_path", "path").replace("path-preferred", "path").replace("path_preferred", "path")
    if profile not in PROFILES: raise ToolError("profile must be one of: path, quiet, road, gravel, mtb.")
    wps = resolve_waypoints(waypoints, region)
    if round_trip: wps = wps + [{k: v for k, v in wps[0].items() if k not in ("kind", "name", "note", "category")}]
    feat = route([(w["lat"], w["lon"]) for w in wps], profile, no_repeat, avoid=_avoid(avoid))
    pts, cum, ele, ivs, pr = analyze(feat)
    ok, stops = None, None
    if osm:
        try: ok, stops = enrich(pts, cum, ivs)
        except Exception: ok = None
    gain, loss, res = smooth_gain(cum, ele)
    maxg, climbs = grades(res)
    total = cum[-1]
    arterial = sum(iv["b"] - iv["a"] for iv in ivs if iv.get("hw") in BUSY and not iv["hw"].startswith("tertiary"))
    share = {c: 0.0 for c in CATS}
    for iv in ivs: share[iv["cat"]] += iv["b"] - iv["a"]
    mph = float(avg_speed_mph or DEFAULT_MPH[profile])
    hours = total / M_PER_MI / mph + gain / 500.0  # +1 h per 500 m climbed
    # waypoint mile markers: nearest point on route, monotonic
    wmarks, j = [], 0
    for w in wps:
        best = min(range(j, len(pts)), key=lambda i: hav((w["lat"], w["lon"]), pts[i]) if i - j < 20000 else 1e12)
        wmarks.append(round(cum[best] / M_PER_MI, 2)); j = best
    rid = new_id()
    title = name or f"{wps[0]['label'].split(',')[0]} to {wps[-1]['label'].split(',')[0]}" if not round_trip else (name or f"Loop from {wps[0]['label'].split(',')[0]}")
    r = {"id": rid, "name": title[:120], "created": int(time.time()), "profile": profile, "avg_speed_mph": mph, "no_repeat": bool(no_repeat), "avoid": list(avoid or []),
         "waypoints": [dict(w, mi=m) for w, m in zip(wps, wmarks)],
         "stats": {"distance_mi": round(total / M_PER_MI, 2), "distance_km": round(total / 1000, 2),
                   "gain_ft": round(gain * FT_PER_M), "gain_m": round(gain), "loss_ft": round(loss * FT_PER_M),
                   "min_ele_ft": round(min(ele) * FT_PER_M), "max_ele_ft": round(max(ele) * FT_PER_M),
                   "max_grade_pct": maxg, "turns": count_turns(cum, pts, [iv["b"] for iv in ivs[:-1]]), "arterial_mi": round(arterial / M_PER_MI, 2), "est_time_min": round(hours * 60), "brouter_time_min": round(float(pr.get("total-time", 0)) / 60)},
         "share_pct": {c: round(v / total * 100, 1) if total else 0 for c, v in share.items()},
         "climbs": climbs[:15],
         "segments": segments(ivs),
         "stops": stops, "osm_enriched": bool(ok),
         "geom": [[round(p[0], 6), round(p[1], 6), round(e, 1), round(d, 1)] for p, e, d in zip(pts, ele, cum)],
         "ivs": [[round(iv["a"], 1), round(iv["b"], 1), iv["cat"]] for iv in ivs]}
    save(r)
    return r

# ---------------------------------------------------------------- outputs
def summary(r, base, detail=True):
    s = r["stats"]; sh = r["share_pct"]
    out = {"route_id": r["id"], "name": r["name"], "profile": PROFILE_LABEL[r["profile"]],
           "distance": f'{s["distance_mi"]} mi ({s["distance_km"]} km)', "climbing": f'{s["gain_ft"]} ft ({s["gain_m"]} m)', "ascent_ft": s["gain_ft"], "descent_ft": s["loss_ft"], "turns": s.get("turns"), "arterial_mi": s.get("arterial_mi"),
           "est_moving_time": f'{s["est_time_min"] // 60}h{s["est_time_min"] % 60:02d}m at ~{r["avg_speed_mph"]:g} mph',
           "max_grade_pct": s["max_grade_pct"], "elevation_range_ft": [s["min_ele_ft"], s["max_ele_ft"]],
           "surface_and_infra_pct": {CAT_LABEL[c]: v for c, v in sh.items() if v >= 0.1},
           "dedicated_path_pct": sh["bike_path"], "road_pct": round(sh["bike_lane"] + sh["quiet_road"] + sh["busy_road"], 1), "gravel_pct": sh["gravel"], "trail_pct": sh["trail"], "sidewalk_other_pct": sh["other"],
           "waypoints": [{k: w[k] for k in ("label", "mi", "kind", "name", "category", "note") if w.get(k) is not None} for w in r["waypoints"]],
           "planned_stops": [{"name": w.get("name") or w["label"], "category": w.get("category"), "mi": w["mi"], "note": w.get("note")} for w in r["waypoints"] if w.get("kind") == "stop"],
           "tour_sights": [{"name": w.get("name") or w["label"], "mi": w["mi"], "note": w.get("note")} for w in r["waypoints"] if w.get("kind") == "sight"],
           "share_url": f'{base}/r/{r["id"]}', "gpx_url": f'{base}/r/{r["id"]}.gpx', "preview_png_url": f'{base}/r/{r["id"]}.png'}
    if detail:
        out["segments"] = [{k: v for k, v in sg.items() if k != "cat"} for sg in r["segments"]]
        out["key_stops"] = r["stops"] if r["stops"] is not None else "unavailable (OpenStreetMap stop lookup timed out; retry with route_summary refresh_osm=true)"
        out["climbs"] = r["climbs"]
    return out

def profile_samples(r, n=80):
    g = r["geom"]; total = g[-1][3]; n = max(10, min(400, n)); out = []; j = 0
    for k in range(n + 1):
        d = total * k / n
        while j < len(g) - 1 and g[j+1][3] < d: j += 1
        out.append([round(d / M_PER_MI, 2), round(g[j][2] * FT_PER_M)])
    return out

def refresh_osm(r):
    pts = [(p[0], p[1]) for p in r["geom"]]; cum = [p[3] for p in r["geom"]]
    ivs = [{"a": a, "b": b, "cat": c} for a, b, c in r["ivs"]]
    ok, stops = (True, r["stops"]) if r.get("osm_enriched") else enrich(pts, cum, ivs)
    if ok and not r.get("osm_enriched"): r["stops"] = stops; r["segments"] = segments(ivs); r["osm_enriched"] = True
    if r.get("bike_network") is None:
        try: r["bike_network"] = bike_network(pts)
        except Exception: pass
    save(r, create=False)
    return bool(ok) and r.get("bike_network") is not None

def gpx(r):
    t = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["created"]))
    name = escape(r["name"])
    o = ['<?xml version="1.0" encoding="UTF-8"?>',
         '<gpx version="1.1" creator="activepath" xmlns="http://www.topografix.com/GPX/1/1">',
         f'<metadata><name>{name}</name><time>{t}</time></metadata>']
    for s in (r["stops"] or []):
        o.append(f'<wpt lat="{s["lat"]}" lon="{s["lon"]}"><name>{escape(s["name"][:30])}</name><type>{escape(s["kind"])}</type></wpt>')
    o.append(f'<trk><name>{name}</name><type>cycling</type><trkseg>')
    for la, lo, e, _ in r["geom"]: o.append(f'<trkpt lat="{la}" lon="{lo}"><ele>{e}</ele></trkpt>')
    o.append('</trkseg></trk></gpx>')
    return "\n".join(o)

def list_routes(limit=20, source=None):
    rows = []
    for rid in os.listdir(RDIR):
        p = os.path.join(RDIR, rid, "route.json")
        if os.path.exists(p): rows.append((os.path.getmtime(p), rid))
    out = []
    for _, rid in sorted(rows, reverse=True):
        if len(out) >= limit: break
        r = load(rid)
        if source and r.get("source", "owner") != source: continue
        out.append({"route_id": rid, "name": r["name"], "source": r.get("source", "owner"), "client": r.get("client"), "profile": r["profile"], "distance_mi": r["stats"]["distance_mi"],
                                   "gain_ft": r["stats"]["gain_ft"], "path_pct": r["share_pct"]["bike_path"],
                                   "created": time.strftime("%Y-%m-%d", time.localtime(r["created"]))})
    return out

def delete(rid):
    d = os.path.dirname(_path(rid))
    if not os.path.isdir(d): raise ToolError("Unknown route_id.")
    for f in os.listdir(d): os.remove(os.path.join(d, f))
    os.rmdir(d)
