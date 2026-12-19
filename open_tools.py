"""Public connector: anyone can plan a route from their own Claude or ChatGPT, no login.

Deliberately narrow: plan, look at and export routes. No listing, renaming, deleting or updating
existing routes, no new map downloads, capped sizes, global rate limits and one route built at a time,
so visitors can't crowd out the owner or fill the disk. Every route is saved on this host tagged
source="public" so the owner can see what was made (list_routes source=public)."""
import threading, time, collections
import engine, tools
from engine import ToolError

PLANS_PER_HOUR, PLANS_PER_DAY = 40, 200
MAX_KM = 250                       # total crow-flies distance between consecutive waypoints
_lock = threading.Lock(); _build = threading.Semaphore(1); _hits = collections.deque()

def _rate():
    t = time.time()
    with _lock:
        while _hits and _hits[0] < t - 86400: _hits.popleft()
        if len(_hits) >= PLANS_PER_DAY or sum(1 for x in _hits if x > t - 3600) >= PLANS_PER_HOUR:
            raise ToolError("The public route planner is busy right now. Try again in a little while.")
        _hits.append(t)

def _clean_wps(wps):
    if not isinstance(wps, list) or not 2 <= len(wps) <= 15: raise ToolError("Use 2 to 15 waypoints.")
    out = []
    for w in wps:
        if isinstance(w, str): out.append(w[:200]); continue
        if not isinstance(w, dict): raise ToolError("Each waypoint is a place string or an object.")
        w = {k: w[k] for k in ("lat", "lon", "query", "label", "kind", "name", "category", "note") if k in w}
        for k, n in (("query", 200), ("label", 120), ("name", 80), ("category", 40), ("note", 200)):
            if k in w: w[k] = str(w[k])[:n]
        out.append(w)
    return out

def _guarded(fn, client):
    def run(a):
        _rate()
        if not _build.acquire(timeout=120): raise ToolError("The planner is busy with another route. Try again in a minute.")
        engine.CTX.no_download = True
        try: return fn(a, client)
        finally: engine.CTX.no_download = False; _build.release()
    return run

def plan_route(a, client):
    wps = engine.resolve_waypoints(_clean_wps(a["waypoints"]), a.get("region"))
    km = sum(engine.hav((p["lat"], p["lon"]), (q["lat"], q["lon"])) for p, q in zip(wps, wps[1:])) / 1000
    if km > MAX_KM: raise ToolError(f"That's about {km:.0f} km between waypoints; the public planner does up to {MAX_KM} km per route.")
    args = {"waypoints": wps, "profile": a.get("profile", "quiet"), "name": str(a.get("name") or "")[:100] or None,
            "round_trip": bool(a.get("round_trip")), "no_repeat": bool(a.get("no_repeat")),
            "avoid": (a.get("avoid") or [])[:10], "_wait": 20}
    if a.get("author"): args["author"] = str(a["author"])[:40]
    if a.get("avg_speed_mph"): args["avg_speed_mph"] = max(4.0, min(30.0, float(a["avg_speed_mph"])))
    args.update(_source="public", _client=client)
    return tools.plan_route(args)

def compare_profiles(a, client):
    profs = [p for p in (a.get("profiles") or ["quiet", "path", "road"]) if p in engine.PROFILES][:3]
    out = tools.compare_profiles({"waypoints": _clean_wps(a["waypoints"]), "profiles": profs, "region": a.get("region"),
                                  "round_trip": bool(a.get("round_trip")), "name": str(a.get("name") or "")[:100] or None,
                                  "_source": "public", "_client": client})
    return out

def _ro(name): return lambda a, client=None: tools.TOOLS[name][3](a)

T = tools.TOOLS
_plan_props = {k: v for k, v in T["plan_route"][2]["properties"].items() if k != "route_id"}
_plan_props["waypoints"] = dict(_plan_props["waypoints"], maxItems=15)
_plan_props["author"] = {"type": "string", "description": "The user's first name or handle, shown as the author on the public routes index. Ask the user; leave out if they prefer not to say."}
PUBLIC = {  # name: (annotations, description, schema, fn(args, client), counts_against_rate)
    "plan_route": (T["plan_route"][0], T["plan_route"][1] + " Default profile here: quiet.",
                   {"type": "object", "properties": _plan_props, "required": ["waypoints"]}, plan_route, True),
    "compare_profiles": (T["compare_profiles"][0], T["compare_profiles"][1], T["compare_profiles"][2], compare_profiles, True),
}
for n in ("route_summary", "elevation_profile", "preview_image", "export_gpx", "geocode"):
    a, d, s, _ = T[n]
    if n == "route_summary": s = {"type": "object", "properties": {"route_id": s["properties"]["route_id"]}, "required": ["route_id"]}
    PUBLIC[n] = (a, d, s, _ro(n), False)

def call(name, args, client):
    a, d, s, fn, limited = PUBLIC[name]
    return _guarded(fn, client)(args) if limited else fn(args, client)

INSTRUCTIONS = ("Active Path: a bike route planner. Plan rides with plan_route: waypoints are addresses/places or lat/lon "
    "(start, optional vias, end; for a loop set round_trip). Profiles: quiet (default: least car traffic, few big roads), "
    "path (max dedicated bike paths), road, gravel, mtb. Add kind:'stop' waypoints for planned stops (food, coffee, breweries) "
    "and kind:'sight' for tour highlights. Always give the user the share_url (an interactive map page with elevation, stats "
    "and GPX/Garmin/Strava export) and summarize distance (mi), climbing (ft) and % on bike paths. Coverage: worldwide "
    "(road, gravel and mountain-bike profiles; detail on surfaces and bike paths varies by country). Every route gets a public map page and is listed, with its author name, on the Active Path routes index.")
