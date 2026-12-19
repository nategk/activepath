# activepath

A self-hosted bike route planner (e.g. on a Raspberry Pi) that you use by chatting with Claude through a remote MCP connector.

You ask Claude for a ride. activepath plans it with [BRouter](https://github.com/abrensch/brouter) and returns:
- distance and climbing
- an elevation profile and the climbs
- the share of the route on dedicated bike paths, roads (with or without a bike lane), gravel and trails
- named stretches ("Rillito River Path, 3.8 mi")
- key stops: water, restrooms, bike shops and repair stands, cafes
- a **public share link** with a pan-and-zoom map, the elevation profile, stats, stops, and GPX, Garmin, Strava and Ride with GPS export
- a **preview PNG** (map, stats and profile) for texting. It is also the link preview, so texting the share link shows it.
- a **GPX** course file

## How it fits together

```
claude.ai ──(HTTPS 443 /activepath/mcp, OAuth + passkey)──▶ Caddy :8080 ──▶ activepath app 127.0.0.1:8796 ──▶ BRouter 127.0.0.1:17777
friends   ──(HTTPS 443 /activepath/<id>/, public)─────────▶ Caddy :8080 ──▶ static files in /srv/activepath/<id>/
```

- **Share pages are static files**: `index.html`, `<name>.gpx` and `preview.png`, written when a route is planned and served read-only by the existing Caddy. The app never serves them.
- **Share links** are `https://<your-host>/activepath/<22-char random id>/`. They are unguessable and unlisted (`noindex`), and anyone with the link can view the route. `delete_route` takes one down.
- **The connector** (`/activepath/mcp`) uses single-user OAuth 2.1 with passkey consent. Enroll a passkey with `bin/admin enroll`, or reuse one from another service on the same host with `bin/admin import-passkeys`. Only the connector paths reach the app; everything else under `/activepath/` is a read-only file server.
- **Map data**: BRouter `.rd5` tiles (5°×5°) live in `~/.local/share/activepath/segments`. Load whole areas with `bin/sync-tiles us` (also `canada`, `mexico`, `europe`, `world`; the US is ~1.8 GB, the whole world ~9.4 GB). Any other place is **downloaded automatically** the first time an owner route needs it (30–200 MB, about 10–60 s); the public connector only routes where tiles are already loaded.
- **Monthly refresh**: `bin/sync-tiles --refresh` re-downloads tiles that brouter.de has rebuilt and restarts BRouter. `deploy/activepath-tiles.{service,timer}` run it on the 3rd of each month.
- **Geocoding**: US Census geocoder for street addresses, then Photon, then Nominatim. All are keyless and public. **Names and stops**: Overpass (OpenStreetMap). Three mirrors are queried at once; this is best effort and fills in after the route itself.
- **Basemap**: CyclOSM bike map by default (OpenStreetMap standard as an alternative), toned toward the brand paper colour. Toggleable layers: official bike paths, route coloured by type, planned stops, tour highlights, water/restrooms/shops. Preview-image tiles are cached in `~/.cache/activepath/tiles-cyclosm`.
- **Look**: the Active Path brand (Field Kit): Instrument Sans (SIL OFL, self-hosted), Olive/Sand/Paper/Meadow/Ochre palette, Sun red reserved for the sun mark and the active route. Fonts, sun mark and favicons live in `static/` and are copied to `<public>/assets/` on publish.

## Routes index
Tapping the logo on any page opens `/activepath/`, a static list of every published route with its author, distance, climbing and created date, filterable by road or dirt. It has a **Create new** button that leads to the start page. It is rebuilt whenever a route is published or deleted. Your routes show `ACTIVEPATH_OWNER_NAME` as author. Visitor routes show the `author` name the visitor gives, or "a visitor via Claude/ChatGPT". A route saved with `"listed": false` keeps its share page but stays off the index. **Manage** on the index signs you in with your passkey (same one as the connector; a 12-hour, HttpOnly, SameSite=Strict cookie scoped to `/activepath/admin`). Each row then gets Rename and Delete. The server checks the cookie, the origin and a custom header on every change, and logs it to the audit table.

## Public connector (anyone can plan)
Share pages have a **Plan your own ride** button that leads to `/activepath/start/`. That page walks a visitor through adding Active Path to their own Claude or ChatGPT, with a copy button for the link and a form that writes their first message. The connector it hands out is `/activepath/open/mcp`. It needs no login, is separate from the owner's `/activepath/mcp`, and is deliberately narrow:
- **Tools**: `plan_route` (new routes only), `compare_profiles`, `route_summary`, `elevation_profile`, `preview_image`, `export_gpx`, `geocode`. Visitors can't list, rename, delete or update routes.
- **Limits**: only regions already on disk (no new map downloads), up to 15 waypoints and 250 km, one visitor route built at a time, and 40 plans an hour / 200 a day in total (`open_tools.py`).
- **Collected**: visitor routes are saved with the owner's, tagged `source: "public"` plus the client (claude / chatgpt). `list_routes source=public` shows them, and `bin/admin audit` shows the `public:*` calls.

## Profiles (`brouter/profiles/`)
| profile | file | what it does |
|---|---|---|
| `path` | `path.brf` | "Max bike path": BRouter's trekking profile with cost multipliers. Dedicated paths ×1, unpaved paths ×1.25, separated tracks ×2.5, quiet streets ×5, roads with a bike lane ×5.5, other roads ×8. It accepts long detours to stay on paths such as Tucson's Loop. |
| `quiet` | `quiet.brf` | Like `path` with milder penalties (paths ×1, quiet streets ×1.5, collectors with a lane ×1.9, arterials ×4–6): mostly paths and quiet streets without long detours. Good for recovery rides and city tours. |
| `road` | `road.brf` | BRouter `fastbike-lowtraffic`: paved, direct, low traffic |
| `gravel` | `gravel.brf` | BRouter `gravel` (quaelnix) |
| `mtb` | `mtb.brf` | BRouter `mtb` with `MTB_factor 0.6` (prefers trails) and a ×4 penalty on sidewalks/footways where bikes aren't explicitly allowed |

To push a route onto a specific path or road, add a via waypoint on it. To keep it out of an area (for example, to take a shortcut instead of riding all the way around a path's corner), pass `avoid: [{lat, lon, radius_m}]`. `no_repeat: true` makes later legs of a loop avoid roads already ridden.

Waypoints can be plain vias or `kind: "stop"` (a planned stop with `name`, `category`, `note`) or `kind: "sight"` (a tour highlight). Stops and sights get their own map layers and lists, and planned stops are numbered on the preview image. Stats include total ascent and descent, turn count and miles on arterials.

## MCP tools
`plan_route`, `compare_profiles`, `route_summary`, `elevation_profile`, `share_link`, `preview_image`, `export_gpx`, `geocode`, `list_routes`, `rename_route`, `delete_route`.

## Exports
- **Garmin**: Garmin has no public course-upload API, so use GPX → Garmin Connect → Courses → Import → Send to device.
- **Strava**: The Strava API can't create routes, so use GPX → strava.com → My Routes → Create New Route → upload. A ride recorded on the Garmin syncs to Strava by itself.
- **Ride with GPS**: GPX upload works today. Their API gained file-upload route creation in July 2026, but it needs an API key you request by email. Possible later extra.

## Files
| path | what |
|---|---|
| `~/activepath` | code (this repo). No secrets. |
| `~/.config/activepath/env` | non-secret config (issuer, public base URL) |
| `~/.local/share/activepath/auth.db` | OAuth state (0600): hashes of tokens and passkey public keys |
| `~/.local/share/activepath/r/<id>/route.json` | saved routes (geometry, stats, stops) |
| `~/.local/share/activepath/segments/*.rd5` | BRouter map tiles |
| `/srv/activepath/<id>/` | published share pages (public) |
| `deploy/` | copies of the systemd units, Caddy snippet, env example |

## Operations
```
systemctl --user status activepath activepath-brouter
journalctl --user -u activepath -n 50
bin/selftest                 # read-only health check (BRouter, app, public endpoints)
bin/admin status|audit|enroll|import-passkeys|revoke-all
bin/add-region W80_N25       # pre-download a tile (or: bin/add-region 25.77,-80.19)
bin/install-brouter          # fresh install: engine + the four preloaded tiles
bin/sync-tiles world         # load map tiles for an area: us | canada | mexico | europe | world
bin/sync-tiles --refresh     # re-download tiles brouter.de has rebuilt (the monthly timer runs this)
systemctl --user list-timers activepath-tiles.timer
```
Example public exposure with Tailscale Funnel (443) paths: `/activepath` and `/.well-known/{oauth-protected-resource,oauth-authorization-server,openid-configuration}/activepath`, all pointing at Caddy `http://127.0.0.1:8080` with the same path. Use `sudo tailscale funnel --bg --https=443 --set-path=...`, never `tailscale serve --https=443`, which would turn 443 into tailnet-only.

Map data © OpenStreetMap contributors (ODbL). Routing: BRouter (MIT).

## Setup (fresh machine)
1. `sudo apt install openjdk-21-jre-headless python3-venv` and clone this repo to `~/activepath`.
2. `python3 -m venv ~/.venvs/activepath && ~/.venvs/activepath/bin/pip install -r requirements.txt`
3. `bin/install-brouter` (engine and the four preloaded tiles).
4. Download map tiles for where people will ride: `bin/sync-tiles world` (~9.5 GB, about 30 to 60 min), or a smaller area such as `bin/sync-tiles us` (~1.8 GB), `canada`, `mexico` or `europe`. Re-run it any time; it only fetches what's missing. The public connector only routes where tiles are loaded.
   Tiles stay local to the server: they live in `~/.local/share/activepath/segments` (read by BRouter on 127.0.0.1 only), are git-ignored (`*.rd5`) and are never copied to the public web root `/srv/activepath`.
5. `cp deploy/env.example ~/.config/activepath/env` and set your hostname. `sudo mkdir -p /srv/activepath && sudo chown $USER /srv/activepath`
6. Copy `deploy/*.service` and `deploy/*.timer` to `~/.config/systemd/user/`, then `systemctl --user enable --now activepath-brouter activepath activepath-tiles.timer` (the timer refreshes tiles on the 3rd of each month).
7. Add `deploy/Caddyfile.snippet` to your Caddy site and publish `/activepath` plus the three `.well-known/*/activepath` paths over HTTPS.
8. `bin/admin enroll`, open the printed link and create a passkey. Then add `https://<your-host>/activepath/mcp` as a custom connector in Claude.

## Ideas / to do
- **Send to Garmin device**: Garmin has a send-to-device path (Garmin Connect course import / the Connect app share target) that would be smoother than downloading a GPX and copying it over. Investigate what a share page can offer (a Connect Courses link, or a Garmin-friendly FIT export) and add it beside the GPX button.

## License
MIT, see [LICENSE](LICENSE). The BRouter routing profiles in `brouter/profiles/` are derived from [BRouter](https://github.com/abrensch/brouter) (MIT). See [THIRD_PARTY.md](THIRD_PARTY.md).
