"""Preview PNG (map + stats + elevation profile) and the static share page."""
import os, io, math, json, html, urllib.request, concurrent.futures as cf
from PIL import Image, ImageDraw, ImageFont
import engine
from engine import CAT_COLOR, CAT_LABEL, CATS, M_PER_MI, FT_PER_M

TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
TS = 256
ATTR = "© OpenStreetMap contributors"
CACHE = os.path.expanduser("~/.cache/activepath/tiles")
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"; FONTB = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
def F(sz, b=False): return ImageFont.truetype(FONTB if b else FONT, sz)

def _tile(z, x, y):
    n = 2 ** z; x %= n
    p = os.path.join(CACHE, str(z), str(x), f"{y}.png")
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        url = TILE_URL.format(z=z, x=x, y=y)
        try: data = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": engine.UA}), timeout=20).read()
        except Exception: return Image.new("RGB", (TS, TS), "#eceae4")
        with open(p + ".tmp", "wb") as f: f.write(data)
        os.replace(p + ".tmp", p)
    try: return Image.open(p).convert("RGB")
    except Exception: return Image.new("RGB", (TS, TS), "#eceae4")

def _wpx(lat, lon, z):  # world pixel at zoom z
    s = TS * 2 ** z; x = (lon + 180) / 360 * s
    y = (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * s
    return x, y

def map_image(r, W, H, pad=60):
    g = r["geom"]; la = [p[0] for p in g]; lo = [p[1] for p in g]
    z = 16
    while z > 3:
        x0, y0 = _wpx(max(la), min(lo), z); x1, y1 = _wpx(min(la), max(lo), z)
        if x1 - x0 <= W - 2 * pad and y1 - y0 <= H - 2 * pad: break
        z -= 1
    x0, y0 = _wpx(max(la), min(lo), z); x1, y1 = _wpx(min(la), max(lo), z)
    ox = (x0 + x1) / 2 - W / 2; oy = (y0 + y1) / 2 - H / 2
    img = Image.new("RGB", (W, H), "#eceae4")
    tiles = [(tx, ty) for tx in range(int(ox // TS), int((ox + W) // TS) + 1) for ty in range(int(oy // TS), int((oy + H) // TS) + 1)]
    with cf.ThreadPoolExecutor(2) as ex:
        for (tx, ty), t in zip(tiles, ex.map(lambda a: _tile(z, *a), tiles)):
            img.paste(t, (int(round(tx * TS - ox)), int(round(ty * TS - oy))))
    # overlay at 2x for anti-aliasing
    S = 2; ov = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0)); d = ImageDraw.Draw(ov)
    P = lambda la_, lo_: tuple(v * S for v in ((_wpx(la_, lo_, z)[0] - ox), (_wpx(la_, lo_, z)[1] - oy)))
    xy = [P(p[0], p[1]) for p in g]; dist = [p[3] for p in g]
    d.line(xy, fill=(255, 255, 255, 235), width=13 * S // 2 * 2, joint="curve")
    k = 0
    for a, b, cat in r["ivs"]:
        seg = []
        while k < len(dist) and dist[k] <= b:
            if dist[k] >= a - 1: seg.append(xy[k])
            k += 1
        if k < len(dist): seg.append(xy[k])
        if len(seg) >= 2: d.line(seg, fill=CAT_COLOR[cat], width=7 * S, joint="curve")
        k = max(0, k - 1)
    for i, (pt, col) in enumerate([(xy[0], "#16a34a"), (xy[-1], "#111827")]):
        R = 13 * S; d.ellipse([pt[0]-R, pt[1]-R, pt[0]+R, pt[1]+R], fill=col, outline="white", width=4 * S)
    for w in r["waypoints"][1:-1]:
        pt = P(w["lat"], w["lon"]); R = 8 * S; d.ellipse([pt[0]-R, pt[1]-R, pt[0]+R, pt[1]+R], fill="white", outline="#111827", width=3 * S)
    ov = ov.resize((W, H), Image.LANCZOS); img.paste(ov, (0, 0), ov)
    dd = ImageDraw.Draw(img); f = F(15); tw = dd.textlength(ATTR, font=f)
    dd.rectangle([W - tw - 16, H - 24, W, H], fill=(255, 255, 255)); dd.text((W - tw - 8, H - 22), ATTR, fill="#444", font=f)
    return img

def profile_image(r, W, H):
    S = 2; im = Image.new("RGB", (W * S, H * S), "white"); d = ImageDraw.Draw(im)
    g = r["geom"]; total = g[-1][3]; eles = [p[2] * FT_PER_M for p in g]
    lo, hi = min(eles), max(eles); span = max(hi - lo, 150); lo -= span * 0.08; hi = lo + span * 1.2
    L, Rm, T, B = 70 * S, 20 * S, 12 * S, 36 * S; pw, ph = W * S - L - Rm, H * S - T - B
    X = lambda dm: L + dm / total * pw; Y = lambda e: T + ph - (e - lo) / (hi - lo) * ph
    # columns coloured by category
    cats = r["ivs"]; ci = 0; gi = 0
    for px in range(pw):
        dm = px / pw * total
        while ci < len(cats) - 1 and cats[ci][1] < dm: ci += 1
        while gi < len(g) - 1 and g[gi + 1][3] < dm: gi += 1
        e = eles[gi]; c = CAT_COLOR[cats[ci][2]]
        d.line([(L + px, Y(e)), (L + px, T + ph)], fill=c + "55" if False else _tint(c, 0.55))
    d.line([(X(p[3]), Y(e)) for p, e in zip(g, eles)], fill="#111827", width=2 * S)
    f = F(13 * S)
    for k in range(5):
        e = lo + (hi - lo) * k / 4; y = Y(e); d.line([(L, y), (L + pw, y)], fill="#e5e7eb", width=1)
        d.text((8 * S, y - 8 * S), f"{round(e, -1):,.0f}", fill="#6b7280", font=f)
    mi = total / M_PER_MI; step = next(s for s in (0.5, 1, 2, 5, 10, 20, 50) if mi / s <= 10)
    v = 0.0
    while v <= mi + 1e-9:
        x = X(v * M_PER_MI); d.line([(x, T + ph), (x, T + ph + 5 * S)], fill="#9ca3af", width=S)
        lbl = f"{v:g}"; d.text((x - d.textlength(lbl, font=f) / 2, T + ph + 8 * S), lbl, fill="#6b7280", font=f); v += step
    d.text((L + pw - 30 * S, T + ph + 8 * S), "", font=f)
    d.text((8 * S, T + ph + 8 * S), "ft / mi", fill="#9ca3af", font=f)
    return im.resize((W, H), Image.LANCZOS)

def _tint(hexc, a):
    c = tuple(int(hexc[i:i+2], 16) for i in (1, 3, 5)); return tuple(int(255 - (255 - v) * a) for v in c)

def fmt_time(m): return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m} min"

def preview_png(r):
    W = 1080; MH = 820; img = Image.new("RGB", (W, 1350), "white"); d = ImageDraw.Draw(img)
    img.paste(map_image(r, W, MH), (0, 0))
    s = r["stats"]; y = MH + 26
    title = r["name"]; f = F(38, True)
    while d.textlength(title, font=f) > W - 80 and len(title) > 10: title = title[:-2]
    if title != r["name"]: title = title.rstrip() + "…"
    d.text((40, y), title, fill="#111827", font=f)
    d.text((40, y + 50), f'{engine.PROFILE_LABEL[r["profile"]]} route', fill="#6b7280", font=F(22))
    y += 96
    cells = [(f'{s["distance_mi"]:.1f} mi', "distance"), (f'{s["gain_ft"]:,} ft', "climbing"),
             (fmt_time(s["est_time_min"]), "est. moving"),
             (f'{int(r["share_pct"]["trail"] + 0.5)}%', "trail") if r["profile"] == "mtb" else
             (f'{r["share_pct"]["gravel"] + r["share_pct"]["trail"]:.0f}%', "unpaved") if r["profile"] == "gravel" else
             (f'{int(r["share_pct"]["bike_path"] + 0.5)}%', "bike path")]
    cw = (W - 80) / 4
    for i, (v, l) in enumerate(cells):
        d.text((40 + i * cw, y), v, fill="#111827", font=F(40, True)); d.text((40 + i * cw, y + 50), l, fill="#6b7280", font=F(20))
    y += 96
    x = 40; bw = W - 80
    for c in CATS:
        p = r["share_pct"][c]
        if p <= 0: continue
        w = bw * p / 100; d.rectangle([x, y, x + w, y + 16], fill=CAT_COLOR[c]); x += w
    y += 26; x = 40; f = F(18)
    for c in CATS:
        p = r["share_pct"][c]
        if p < 0.5: continue
        lbl = f"{CAT_LABEL[c]} {p:.0f}%"; d.rectangle([x, y + 4, x + 14, y + 18], fill=CAT_COLOR[c]); d.text((x + 20, y), lbl, fill="#374151", font=f)
        x += 20 + d.textlength(lbl, font=f) + 22
    y += 40
    img.paste(profile_image(r, W - 40, 1350 - y - 14), (10, y))
    b = io.BytesIO(); img.save(b, "PNG", optimize=True); return b.getvalue()

# ---------------------------------------------------------------- static share page
def _thin(g, maxn=2500):
    step = max(1, len(g) // maxn); out = g[::step]
    if out[-1] is not g[-1]: out.append(g[-1])
    return out

PAGE = open(os.path.join(os.path.dirname(__file__), "share.html")).read()

def share_page(r, base):
    url = f'{base}/{r["id"]}/'
    g = _thin(r["geom"])
    data = {"name": r["name"], "profile": engine.PROFILE_LABEL[r["profile"]], "stats": r["stats"], "share": r["share_pct"],
            "ivs": r["ivs"], "geom": [[p[0], p[1], round(p[2] * FT_PER_M), round(p[3])] for p in g],
            "waypoints": [{"label": w["label"], "mi": w["mi"], "lat": w["lat"], "lon": w["lon"]} for w in r["waypoints"]],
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
