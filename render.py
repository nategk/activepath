"""Preview PNG (map + stats + elevation profile) and the static share page."""
import os, io, math, json, html, urllib.request, concurrent.futures as cf
from PIL import Image, ImageDraw, ImageFont, ImageOps
import engine
from engine import CAT_COLOR, CAT_LABEL, CATS, M_PER_MI, FT_PER_M

# Bike map tiles (CyclOSM) to match the share page's default layer, warmed toward the brand paper.
TILE_URL = "https://{s}.tile-cyclosm.openstreetmap.fr/cyclosm/{z}/{x}/{y}.png"
TS = 256
ATTR = "© OpenStreetMap contributors · CyclOSM"
CACHE = os.path.expanduser("~/.cache/activepath/tiles-cyclosm")
HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "static", "InstrumentSans.ttf")
DISC = os.path.join(HERE, "static", "disc-256.png")
# Active Path brand (Field Kit)
SUN, OLIVE, SAND, PAPER, MEADOW, OCHRE = "#FF3F3F", "#4E4F3D", "#D7CBB2", "#ECE5D0", "#999A67", "#C19862"
MUTED = "#8A8A75"; HAIR = "#D2C9B2"

def F(sz, weight="Regular"):
    f = ImageFont.truetype(FONT, sz)
    try: f.set_variation_by_name(weight)
    except Exception: pass
    return f

def _rgb(h): return tuple(int(h[i:i+2], 16) for i in (1, 3, 5))

def _tile(z, x, y):
    n = 2 ** z; x %= n
    p = os.path.join(CACHE, str(z), str(x), f"{y}.png")
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        url = TILE_URL.format(s="abc"[(x + y) % 3], z=z, x=x, y=y)
        try: data = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": engine.UA}), timeout=20).read()
        except Exception: return Image.new("RGB", (TS, TS), SAND)
        with open(p + ".tmp", "wb") as f: f.write(data)
        os.replace(p + ".tmp", p)
    try: return Image.open(p).convert("RGB")
    except Exception: return Image.new("RGB", (TS, TS), SAND)

def _warm(img):
    """Approximate the page's CSS filter: keep the bike-map detail, pull colour toward the brand paper."""
    toned = ImageOps.colorize(ImageOps.grayscale(img), black="#3F4033", white="#F2ECDA")
    return Image.blend(img, toned, 0.58)

def _wpx(lat, lon, z):  # world pixel at zoom z
    s = TS * 2 ** z; x = (lon + 180) / 360 * s
    y = (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * s
    return x, y

def _dot(d, pt, R, fill, ring=None, rw=0):
    d.ellipse([pt[0]-R, pt[1]-R, pt[0]+R, pt[1]+R], fill=fill, outline=ring, width=rw)

def map_image(r, W, H, pad=70):
    g = r["geom"]; la = [p[0] for p in g]; lo = [p[1] for p in g]
    z = 16
    while z > 3:
        x0, y0 = _wpx(max(la), min(lo), z); x1, y1 = _wpx(min(la), max(lo), z)
        if x1 - x0 <= W - 2 * pad and y1 - y0 <= H - 2 * pad: break
        z -= 1
    x0, y0 = _wpx(max(la), min(lo), z); x1, y1 = _wpx(min(la), max(lo), z)
    ox = (x0 + x1) / 2 - W / 2; oy = (y0 + y1) / 2 - H / 2
    img = Image.new("RGB", (W, H), SAND)
    tiles = [(tx, ty) for tx in range(int(ox // TS), int((ox + W) // TS) + 1) for ty in range(int(oy // TS), int((oy + H) // TS) + 1)]
    with cf.ThreadPoolExecutor(2) as ex:
        for (tx, ty), t in zip(tiles, ex.map(lambda a: _tile(z, *a), tiles)):
            img.paste(t, (int(round(tx * TS - ox)), int(round(ty * TS - oy))))
    img = _warm(img)
    S = 2; ov = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0)); d = ImageDraw.Draw(ov)
    P = lambda la_, lo_: ((_wpx(la_, lo_, z)[0] - ox) * S, (_wpx(la_, lo_, z)[1] - oy) * S)
    for line in r.get("bike_network") or []:          # official bike paths, meadow
        if len(line) > 1: d.line([P(a, b) for a, b in line], fill=_rgb(MEADOW) + (215,), width=3 * S, joint="curve")
    xy = [P(p[0], p[1]) for p in g]
    d.line(xy, fill=_rgb(PAPER) + (245,), width=14 * S, joint="curve")   # paper casing
    d.line(xy, fill=SUN, width=7 * S, joint="curve")                      # the active route
    _dot(d, xy[0], 12 * S, OLIVE, PAPER, 4 * S)
    if math.dist(xy[0], xy[-1]) > 20 * S: _dot(d, xy[-1], 12 * S, OLIVE, PAPER, 4 * S)
    k = 0; fb = F(17 * S, "SemiBold")
    for w in r["waypoints"][1:-1]:
        pt = P(w["lat"], w["lon"])
        if w.get("kind") == "stop":
            k += 1; _dot(d, pt, 16 * S, PAPER, OLIVE, 3 * S); t = str(k)
            d.text((pt[0], pt[1]), t, fill=OLIVE, font=fb, anchor="mm")
        elif w.get("kind") == "sight":
            _dot(d, pt, 8 * S, OLIVE, PAPER, 3 * S)
    ov = ov.resize((W, H), Image.LANCZOS); img.paste(ov, (0, 0), ov)
    dd = ImageDraw.Draw(img); f = F(14); tw = dd.textlength(ATTR, font=f)
    dd.rounded_rectangle([W - tw - 26, H - 30, W - 8, H - 8], radius=8, fill=PAPER); dd.text((W - tw - 17, H - 19), ATTR, fill=MUTED, font=f, anchor="lm")
    return img

def profile_image(r, W, H):
    S = 2; im = Image.new("RGB", (W * S, H * S), PAPER); d = ImageDraw.Draw(im)
    g = r["geom"]; total = g[-1][3]; eles = [p[2] * FT_PER_M for p in g]
    lo, hi = min(eles), max(eles); span = max(hi - lo, 150); lo -= span * 0.08; hi = lo + span * 1.2
    L, Rm, T, B = 78 * S, 12 * S, 10 * S, 34 * S; pw, ph = W * S - L - Rm, H * S - T - B
    X = lambda dm: L + dm / total * pw; Y = lambda e: T + ph - (e - lo) / (hi - lo) * ph
    f = F(14 * S)
    for k in range(4):
        e = lo + (hi - lo) * k / 3; y = Y(e); d.line([(L, y), (L + pw, y)], fill=HAIR, width=S)
        d.text((0, y), f"{round(e, -1):,.0f} ft", fill=MUTED, font=f, anchor="lm")
    pts = [(X(p[3]), Y(e)) for p, e in zip(g, eles)]
    fill = Image.new("RGBA", im.size, (0, 0, 0, 0)); fd = ImageDraw.Draw(fill)
    fd.polygon([(X(0), T + ph)] + pts + [(X(total), T + ph)], fill=_rgb(MEADOW) + (110,))
    im.paste(fill, (0, 0), fill); d = ImageDraw.Draw(im)
    d.line(pts, fill=OLIVE, width=2 * S, joint="curve")
    mi = total / M_PER_MI; step = next(s for s in (0.5, 1, 2, 5, 10, 20, 50) if mi / s <= 10)
    v = 0.0
    while v <= mi + 1e-9:
        x = X(v * M_PER_MI); lbl = f"{v:g}" + (" mi" if v == 0 else "")
        d.text((x, T + ph + 18 * S), lbl, fill=MUTED, font=f, anchor="mm" if v else "lm"); v += step
    k = 0
    for w in r["waypoints"]:
        if w.get("kind") == "stop":
            k += 1; x = X(w["mi"] * M_PER_MI); _dot(d, (x, T + ph), 4 * S, OLIVE)
    return im.resize((W, H), Image.LANCZOS)

def fmt_time(m): return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m} min"

def preview_png(r):
    W, H, M = 1080, 1350, 48; MH = 800
    img = Image.new("RGB", (W, H), PAPER); d = ImageDraw.Draw(img)
    # map card with rounded corners
    mp = map_image(r, W - 2 * M, MH - M); mask = Image.new("L", mp.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, mp.size[0] - 1, mp.size[1] - 1], radius=28, fill=255)
    img.paste(mp, (M, M), mask)
    # lockup over the map: glass chip, stacked name, sun disc to the right
    # lockup per the brand signature: Foothills disc on the left, stacked name (Regular, -4%) on the right
    mk = 48; fs = round(mk * .653); lh = round(mk * .544); gap = round(mk * .238)
    fl = F(fs); tw = max(d.textlength("Active", font=fl), d.textlength("Path", font=fl))
    cw_, ch_ = int(16 + mk + gap + tw + 18), mk + 28
    chip = Image.new("RGBA", (cw_, ch_), _rgb(PAPER) + (235,)); cm = Image.new("L", chip.size, 0)
    ImageDraw.Draw(cm).rounded_rectangle([0, 0, cw_ - 1, ch_ - 1], radius=18, fill=255); img.paste(chip, (M + 16, M + 16), cm)
    disc = Image.open(DISC).convert("RGBA").resize((mk, mk), Image.LANCZOS); img.paste(disc, (M + 32, M + 30), disc)
    tx = M + 32 + mk + gap; ty = M + 30 + mk / 2
    cap = fl.getbbox("A", anchor="ls")[1] * -1; b1 = ty - (lh + cap) / 2 + cap
    d.text((tx, b1), "Active", fill=OLIVE, font=fl, anchor="ls"); d.text((tx, b1 + lh), "Path", fill=OLIVE, font=fl, anchor="ls")
    s = r["stats"]; y = MH + 22
    d.text((M, y), f'{engine.PROFILE_LABEL[r["profile"]]} route'.upper(), fill=MUTED, font=F(17, "SemiBold"))
    title = r["name"]; sz = 44
    while sz > 34 and ImageDraw.Draw(img).textlength(title, font=F(sz, "SemiBold")) > W - 2 * M: sz -= 2
    f = F(sz, "SemiBold")
    while d.textlength(title, font=f) > W - 2 * M and len(title) > 10: title = title[:-2]
    if title != r["name"]: title = title.rstrip(" ,:&") + "…"
    d.text((M, y + 26), title, fill=OLIVE, font=f)
    y += 92; d.line([(M, y), (W - M, y)], fill=HAIR, width=2); y += 16
    cells = [(f'{s["distance_mi"]:.1f} mi', "distance"), (f'↑ {s["gain_ft"]:,} ft', f'↓ {s["loss_ft"]:,} ft descent'),
             (fmt_time(s["est_time_min"]), "est. moving"),
             (f'{int(r["share_pct"]["trail"] + 0.5)}%', "trail") if r["profile"] == "mtb" else
             (f'{r["share_pct"]["gravel"] + r["share_pct"]["trail"]:.0f}%', "unpaved") if r["profile"] == "gravel" else
             (f'{int(r["share_pct"]["bike_path"] + 0.5)}%', "on bike paths")]
    cw = (W - 2 * M) / 4
    for i, (v, l) in enumerate(cells):
        d.text((M + i * cw, y), v, fill=OLIVE, font=F(40, "SemiBold")); d.text((M + i * cw, y + 50), l, fill=MUTED, font=F(19))
    y += 92
    # type bar (pill) + key
    bar = Image.new("RGB", (W - 2 * M, 12), PAPER); bd = ImageDraw.Draw(bar); x = 0
    for c in CATS:
        p = r["share_pct"][c]
        if p <= 0: continue
        w_ = (W - 2 * M) * p / 100; bd.rectangle([x, 0, x + w_, 12], fill=CAT_COLOR[c]); x += w_
    bm = Image.new("L", bar.size, 0); ImageDraw.Draw(bm).rounded_rectangle([0, 0, bar.size[0] - 1, 11], radius=6, fill=255)
    img.paste(bar, (M, y), bm); y += 24; x = M; f = F(18)
    for c in CATS:
        p = r["share_pct"][c]
        if p < 0.5: continue
        lbl = f"{CAT_LABEL[c]} {p:.0f}%"; wdt = 18 + d.textlength(lbl, font=f) + 22
        if x + wdt > W - M: x = M; y += 28
        _dot(d, (x + 5, y + 12), 5, CAT_COLOR[c]); d.text((x + 16, y), lbl, fill=OLIVE, font=f); x += wdt
    y += 36
    stops = [w for w in r["waypoints"] if w.get("kind") == "stop"]
    if stops:
        x = M; f = F(18); fb = F(14, "SemiBold")
        for i, w in enumerate(stops, 1):
            lbl = f'{(w.get("name") or w["label"]).split(" (")[0][:28]} · mi {w["mi"]:.0f}'
            wdt = 30 + d.textlength(lbl, font=f) + 22
            if x + wdt > W - M: x = M; y += 30
            _dot(d, (x + 11, y + 12), 11, PAPER, OLIVE, 2); d.text((x + 11, y + 12), str(i), fill=OLIVE, font=fb, anchor="mm")
            d.text((x + 30, y), lbl, fill=OLIVE, font=f); x += wdt
        y += 36
    img.paste(profile_image(r, W - 2 * M + 8, H - y - 30), (M - 8, y + 4))
    b = io.BytesIO(); img.save(b, "PNG", optimize=True); return b.getvalue()

# ---------------------------------------------------------------- static share page
def _thin(g, maxn=2500):
    step = max(1, len(g) // maxn); out = g[::step]
    if out[-1] is not g[-1]: out.append(g[-1])
    return out

PAGE = open(os.path.join(HERE, "share.html")).read()

def share_page(r, base):
    url = f'{base}/{r["id"]}/'
    g = _thin(r["geom"])
    data = {"name": r["name"], "profile": engine.PROFILE_LABEL[r["profile"]], "stats": r["stats"], "share": r["share_pct"],
            "ivs": r["ivs"], "geom": [[p[0], p[1], round(p[2] * FT_PER_M), round(p[3])] for p in g],
            "waypoints": [{k: w[k] for k in ("label", "mi", "lat", "lon", "kind", "name", "category", "note") if w.get(k) is not None} for w in r["waypoints"]],
            "network": r.get("bike_network") or [],
            "segments": r["segments"], "stops": r["stops"] or [], "climbs": r["climbs"], "avg_mph": r["avg_speed_mph"],
            "colors": CAT_COLOR, "labels": CAT_LABEL, "gpx": gpx_name(r), "created": r["created"]}
    s = r["stats"]
    desc = (f'{s["distance_mi"]:.1f} mi · {s["gain_ft"]:,} ft climbing · {int(r["share_pct"]["bike_path"] + 0.5)}% bike path · '
            f'{engine.PROFILE_LABEL[r["profile"]]} route')
    js = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return (PAGE.replace("{{TITLE}}", html.escape(r["name"])).replace("{{DESC}}", html.escape(desc))
                .replace("{{URL}}", html.escape(url)).replace("{{IMG}}", html.escape(url + "preview.png")).replace("{{DATA}}", js))

def gpx_name(r):
    import re
    slug = re.sub(r"[^A-Za-z0-9]+", "-", r["name"]).strip("-").lower()[:60] or "route"
    return slug + ".gpx"
