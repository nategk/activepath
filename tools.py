"""MCP tool implementations + static publishing to /srv/activepath (served read-only by Caddy)."""
import os, json, base64, threading, logging
import engine, render
from engine import ToolError

PUBLIC = os.environ.get("ACTIVEPATH_PUBLIC_DIR", "/srv/activepath")
BASE = os.environ.get("ACTIVEPATH_PUBLIC_BASE", "http://localhost:8080/activepath").rstrip("/")
log = logging.getLogger("activepath")
_locks = {}

ASSETS = ("foothills-red-disc.svg", "favicon.svg", "favicon-32.png", "apple-touch-icon.png", "brand.css", "check.svg",
          "valley.jpg", "valley-610.jpg", "app.js", "instrument-sans-latin.woff2", "instrument-sans-latin-ext.woff2")

def publish_assets():
    """Copy the shared brand assets (fonts, sun mark, favicons) to <public>/assets when they changed."""
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    d = os.path.join(PUBLIC, "assets"); os.makedirs(d, exist_ok=True); os.chmod(d, 0o755)
    for fn in ASSETS:
        data = open(os.path.join(src, fn), "rb").read(); dst = os.path.join(d, fn)
        if os.path.exists(dst) and open(dst, "rb").read() == data: continue
        tmp = os.path.join(d, "." + fn + ".tmp")
        with open(tmp, "wb") as f: f.write(data)
        os.chmod(tmp, 0o644); os.replace(tmp, dst)
    # "Plan your own ride" landing page for the public connector
    sd = os.path.join(PUBLIC, "start"); os.makedirs(sd, exist_ok=True); os.chmod(sd, 0o755)
    data = open(os.path.join(src, "start.html"), "rb").read(); dst = os.path.join(sd, "index.html")
    if not (os.path.exists(dst) and open(dst, "rb").read() == data):
        with open(dst + ".tmp", "wb") as f: f.write(data)
        os.chmod(dst + ".tmp", 0o644); os.replace(dst + ".tmp", dst)

OWNER_NAME = os.environ.get("ACTIVEPATH_OWNER_NAME", "Owner")

def author_of(r):
    if r.get("author"): return r["author"]
    if r.get("source") == "public":
        return "a visitor" + {"claude": " via Claude", "chatgpt": " via ChatGPT"}.get(r.get("client"), "")
    return OWNER_NAME

def publish_index():
    """Rewrite <public>/index.html: every listed route with author and created date, newest first."""
    rows = []
    for rid in os.listdir(engine.RDIR):
        try: r = engine.load(rid)
        except Exception: continue
        if r.get("listed", True) is False or not os.path.isdir(os.path.join(PUBLIC, rid)): continue
        rows.append({"id": rid, "name": r["name"], "author": author_of(r), "created": r["created"], "profile": r["profile"],
                     "label": engine.PROFILE_LABEL[r["profile"]], "mi": r["stats"]["distance_mi"], "ft": r["stats"]["gain_ft"]})
    rows.sort(key=lambda x: -x["created"])
    tpl = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "index.html")).read()
    html = tpl.replace("{{DATA}}", json.dumps(rows, separators=(",", ":")).replace("</", "<\\/"))
    tmp = os.path.join(PUBLIC, ".index.html.tmp")
    with open(tmp, "w") as f: f.write(html)
    os.chmod(tmp, 0o644); os.replace(tmp, os.path.join(PUBLIC, "index.html"))

def publish(r):
    """Write index.html, <slug>.gpx, preview.png for one route (atomic per file)."""
    if not os.path.exists(engine._path(r["id"])): return  # deleted meanwhile (e.g. background enrichment finishing late)
    publish_assets()
    d = os.path.join(PUBLIC, r["id"]); os.makedirs(d, exist_ok=True); os.chmod(d, 0o755)
    old = [f for f in os.listdir(d) if f.endswith(".gpx")]
    files = {"index.html": render.share_page(r, BASE).encode(), render.gpx_name(r): engine.gpx(r).encode(), "preview.png": render.preview_png(r)}
    for fn, data in files.items():
        tmp = os.path.join(d, "." + fn + ".tmp")
        with open(tmp, "wb") as f: f.write(data)
        os.chmod(tmp, 0o644); os.replace(tmp, os.path.join(d, fn))
    for fn in old:
        if fn not in files: os.remove(os.path.join(d, fn))
    publish_index()

def unpublish(rid):
    d = os.path.join(PUBLIC, rid)
    if os.path.isdir(d):
        for f in os.listdir(d): os.remove(os.path.join(d, f))
        os.rmdir(d)
    publish_index()

def links(r):
    u = f"{BASE}/{r['id']}/"
    return {"share_url": u, "gpx_url": u + render.gpx_name(r), "preview_png_url": u + "preview.png"}

def _summary(r, detail=True):
    out = engine.summary(r, BASE, detail); out.update(links(r))
    if r.get("stops") is None and detail:
        out["key_stops"] = "still loading from OpenStreetMap (usually under a minute); call route_summary again shortly"
    return out

def _enrich_bg(rid, retries=(0, 30, 120, 300, 900)):
    """Fill in path names + stops from OpenStreetMap; public Overpass servers are often busy, so retry with backoff."""
    import time
    for wait in retries:
        time.sleep(wait)
        try:
            r = engine.load(rid)
            done = engine.refresh_osm(r); publish(engine.load(rid))
            if done: return
        except ToolError: return  # route deleted meanwhile
        except Exception: log.exception("background enrich failed for a route")

def plan_route(a):
    keep = None
    if a.get("route_id"): keep = engine.load(a["route_id"])  # update in place: same share link
    r = engine.build(a["waypoints"], a.get("profile", "path"), a.get("name") or (keep or {}).get("name"), a.get("region"), bool(a.get("round_trip")),
                     a.get("avg_speed_mph"), osm=False, no_repeat=bool(a.get("no_repeat")), avoid=a.get("avoid"))
    if a.get("_source"): r["source"], r["client"] = a["_source"], a.get("_client")
    if a.get("author"): r["author"] = str(a["author"]).strip()[:40]
    elif keep and keep.get("author"): r["author"] = keep["author"]
    if keep:
        new_id = r["id"]; r["id"] = keep["id"]; r["created"] = keep["created"]; engine.delete(new_id); unpublish(new_id)
    engine.save(r); publish(r)
    t = threading.Thread(target=_enrich_bg, args=(r["id"],), daemon=True); t.start(); t.join(float(a.get("_wait", 40)))
    r = engine.load(r["id"])
    return _summary(r)

def compare_profiles(a):
    out = []
    for p in a.get("profiles") or ("path", "gravel", "road"):
        try:
            r = engine.build(a["waypoints"], p, a.get("name"), a.get("region"), bool(a.get("round_trip")), None, osm=False)
            if a.get("_source"): r["source"], r["client"] = a["_source"], a.get("_client")
            engine.save(r); publish(r); threading.Thread(target=_enrich_bg, args=(r["id"],), daemon=True).start()
            s = _summary(r, detail=False)
            out.append({k: s[k] for k in ("route_id", "profile", "distance", "climbing", "est_moving_time", "dedicated_path_pct", "road_pct", "gravel_pct", "trail_pct", "share_url")})
        except ToolError as e: out.append({"profile": p, "error": str(e)})
    return {"routes": out, "note": "Each is saved; use route_summary(route_id) for stretches and stops."}

def route_summary(a):
    r = engine.load(a["route_id"])
    if a.get("refresh_osm"):
        r["osm_enriched"] = False; r["bike_network"] = None; engine.save(r)
        engine.refresh_osm(r); r = engine.load(r["id"]); publish(r)
    return _summary(r)

def elevation_profile(a):
    r = engine.load(a["route_id"]); s = r["stats"]
    return {"route_id": r["id"], "units": "[mile, feet]", "samples": engine.profile_samples(r, int(a.get("points", 60))),
            "gain_ft": s["gain_ft"], "loss_ft": s["loss_ft"], "min_ft": s["min_ele_ft"], "max_ft": s["max_ele_ft"],
            "max_grade_pct": s["max_grade_pct"], "climbs": r["climbs"], "chart_on_share_page": links(r)["share_url"]}

def share_link(a):
    r = engine.load(a["route_id"])
    if a.get("name"): r["name"] = str(a["name"])[:120]; engine.save(r)
    publish(r)
    return dict(links(r), note="Public, unlisted link: anyone with it can view (no login). Texting it shows the preview image.")

def preview_image(a):
    r = engine.load(a["route_id"]); l = links(r)
    png = open(os.path.join(PUBLIC, r["id"], "preview.png"), "rb").read() if os.path.exists(os.path.join(PUBLIC, r["id"], "preview.png")) else render.preview_png(r)
    return ({"preview_png_url": l["preview_png_url"], "share_url": l["share_url"], "size": "1080x1350"},
            [{"type": "image", "data": base64.b64encode(png).decode(), "mimeType": "image/png"}])

def export_gpx(a):
    r = engine.load(a["route_id"]); l = links(r)
    out = {"gpx_url": l["gpx_url"], "filename": render.gpx_name(r), "points": len(r["geom"]),
           "garmin": "Garmin Connect (web) → Training & Planning → Courses → Import → choose the GPX → save as cycling course → Send to device.",
           "strava": "strava.com → My Routes → Create New Route → upload icon → GPX. Or just ride it on Garmin; the ride syncs to Strava.",
           "ride_with_gps": "ridewithgps.com/upload → upload the GPX → save as route."}
    if a.get("include_text"):
        g = engine.gpx(r)
        if len(g) > 400000: out["gpx_text"] = "too large to inline; use gpx_url"
        else: out["gpx_text"] = g
    return out

def geocode(a):
    near = engine.region_center(a.get("region")) if a.get("region") else None
    return {"candidates": engine.geocode(a["query"], near)[:5]}

def list_routes(a): return {"routes": engine.list_routes(int(a.get("limit", 20)), a.get("source")), "regions_loaded": engine.regions_loaded()}

def rename_route(a):
    r = engine.load(a["route_id"]); r["name"] = str(a["name"])[:120]; engine.save(r); publish(r); return {"ok": True, **links(r)}

def delete_route(a):
    engine.load(a["route_id"]); unpublish(a["route_id"]); engine.delete(a["route_id"])
    return {"deleted": a["route_id"], "note": "Share link, GPX and preview are gone."}

WPO = {"type": "object", "properties": {
    "lat": {"type": "number"}, "lon": {"type": "number"}, "query": {"type": "string", "description": "Address/place to geocode (instead of lat/lon)"},
    "label": {"type": "string"}, "kind": {"type": "string", "enum": ["via", "stop", "sight"], "description": "via = just routing; stop = planned stop (food, drinks, coffee...); sight = tour highlight"},
    "name": {"type": "string"}, "category": {"type": "string", "description": "For stops, e.g. 'Sonoran hot dogs', 'Brewery (patio)'"}, "note": {"type": "string"}}}
WP = {"type": "array", "minItems": 2, "maxItems": 25, "description": "Ordered points: start, vias/stops/sights, end. Each is an address/place string (e.g. '100 N Stone Ave, Tucson') or an object (lat/lon or query, plus optional kind/name/category/note). Use vias to force a path, e.g. a point on the Rillito path. For a loop, repeat the start at the end.",
      "items": {"anyOf": [{"type": "string"}, WPO]}}
PROF = {"type": "string", "enum": ["path", "quiet", "gravel", "road", "mtb"], "description": "path = max dedicated bike paths (e.g. Tucson's Loop), accepts long detours; quiet = least car traffic and fewest arterials without big detours (good for recovery/social rides); gravel = gravel bike, avoids traffic, likes unpaved; road = road bike, paved, low-traffic but direct; mtb = mountain bike, prefers trails/singletrack."}
RID = {"type": "string", "description": "route_id from plan_route / list_routes"}
REG = {"type": "string", "description": "Optional geocoding bias: tucson, nyc, la, milwaukee"}
RO = {"readOnlyHint": True, "openWorldHint": False}
W = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}

TOOLS = {  # name: (annotations, description, schema, fn)
    "plan_route": (dict(W, title="Plan a bike route"),
        "Plan a bike route and publish its share page. Returns distance, climbing, est. time, % on dedicated bike paths vs roads vs gravel, named stretches, key stops (water, restrooms, bike shops, cafes), and links (share page with interactive map, GPX, preview PNG). Preloaded map data: Arizona/Tucson, NYC, LA, Milwaukee; other places worldwide download automatically on first use (adds ~10-60 s).",
        {"type": "object", "properties": {"waypoints": WP, "profile": PROF, "name": {"type": "string", "description": "Optional route title"}, "region": REG,
         "round_trip": {"type": "boolean", "description": "Return to the start at the end"}, "avg_speed_mph": {"type": "number", "description": "For the time estimate (default path/quiet 13, gravel 12, road 16, mtb 9)"},
         "no_repeat": {"type": "boolean", "description": "For loops: later legs avoid roads already ridden (except near their own start/end)"},
         "avoid": {"type": "array", "maxItems": 50, "description": "Areas the route must not enter, e.g. to force a shortcut instead of riding all the way around",
                   "items": {"type": "object", "properties": {"lat": {"type": "number"}, "lon": {"type": "number"}, "radius_m": {"type": "number", "description": "20-5000, default 300"}}, "required": ["lat", "lon"]}},
         "author": {"type": "string", "description": "Name shown as the route's author on the routes index (optional)"},
         "route_id": {"type": "string", "description": "Update this existing route in place (keeps its share link)"}},
         "required": ["waypoints"]}, plan_route),
    "compare_profiles": (dict(W, title="Compare road / gravel / path"),
        "Plan the same waypoints with several profiles (default path, gravel, road) and compare distance, climbing and path/road/gravel share.",
        {"type": "object", "properties": {"waypoints": WP, "profiles": {"type": "array", "items": PROF}, "region": REG, "round_trip": {"type": "boolean"}, "name": {"type": "string"}}, "required": ["waypoints"]}, compare_profiles),
    "route_summary": (dict(RO, title="Route summary"),
        "Full summary of a saved route: stats, surface/infra share, stretch-by-stretch segments, key stops, climbs, links.",
        {"type": "object", "properties": {"route_id": RID, "refresh_osm": {"type": "boolean", "description": "Re-fetch names/stops from OpenStreetMap"}}, "required": ["route_id"]}, route_summary),
    "elevation_profile": (dict(RO, title="Elevation profile"),
        "Sampled elevation profile [mile, feet] plus climbs and max grade.",
        {"type": "object", "properties": {"route_id": RID, "points": {"type": "integer", "minimum": 10, "maximum": 400}}, "required": ["route_id"]}, elevation_profile),
    "share_link": (dict(W, title="Share link"),
        "Public share link (interactive map, elevation, stats, stops, GPX/Garmin/Strava export). Optionally rename the route first.",
        {"type": "object", "properties": {"route_id": RID, "name": {"type": "string"}}, "required": ["route_id"]}, share_link),
    "preview_image": (dict(RO, title="Preview image"),
        "PNG preview (map + stats + elevation profile) for texting; returns the image and its public URL.",
        {"type": "object", "properties": {"route_id": RID}, "required": ["route_id"]}, preview_image),
    "export_gpx": (dict(RO, title="Export GPX"),
        "GPX course file URL for Garmin Connect / Ride with GPS / Strava import, with import steps. include_text returns the GPX inline.",
        {"type": "object", "properties": {"route_id": RID, "include_text": {"type": "boolean"}}, "required": ["route_id"]}, export_gpx),
    "geocode": (dict(RO, title="Find a place"),
        "Look up an address or place; returns candidates with coordinates. Useful to check a waypoint before planning.",
        {"type": "object", "properties": {"query": {"type": "string"}, "region": REG}, "required": ["query"]}, geocode),
    "list_routes": (dict(RO, title="List routes"),
        "Recently planned routes (yours and ones visitors made through the public connector; see source) and which map regions are loaded.",
        {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 100},
         "source": {"type": "string", "enum": ["owner", "public"], "description": "Only your routes (owner) or only visitors' routes (public)"}}, "required": []}, list_routes),
    "rename_route": (dict(W, title="Rename route"), "Rename a route (updates its share page).",
        {"type": "object", "properties": {"route_id": RID, "name": {"type": "string"}}, "required": ["route_id", "name"]}, rename_route),
    "delete_route": (dict(W, destructiveHint=True, title="Delete route"), "Delete a route and take down its share link.",
        {"type": "object", "properties": {"route_id": RID}, "required": ["route_id"]}, delete_route),
}
