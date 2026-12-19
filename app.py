"""activepath connector: single-user OAuth 2.1 (passkey consent) + stateless streamable-HTTP MCP endpoint.
Public share pages are NOT served here; they are static files under /srv/activepath served by Caddy."""
import os, json, secrets, base64, hashlib, re, asyncio, logging, sys, time
from urllib.parse import urlparse, urlencode
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, HTMLResponse, Response
from webauthn import (generate_registration_options, verify_registration_response, generate_authentication_options,
    verify_authentication_response, options_to_json)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (UserVerificationRequirement, AuthenticatorSelectionCriteria, ResidentKeyRequirement, PublicKeyCredentialDescriptor)
from store import db, h, now, meta, set_meta, audit
from engine import ToolError
from tools import TOOLS

ISSUER = os.environ["ACTIVEPATH_ISSUER"].rstrip("/"); RP_ID = os.environ["ACTIVEPATH_RP_ID"]
ORIGINS = [o.strip() for o in os.environ["ACTIVEPATH_ORIGINS"].split(",")]
RESOURCE = ISSUER + "/mcp"
SCOPES = ["activepath"]
ALLOWED_REDIRECT_HOSTS = {"claude.ai", "claude.com", "www.claude.ai"}
ACCESS_TTL, REFRESH_TTL, CODE_TTL = 3600, 30*86400, 300
PENDING, CHALLENGES = {}, {}
PREFIX = urlparse(ISSUER).path.rstrip("/")
PROTOCOLS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
INSTRUCTIONS = ("activepath: the user's self-hosted bike route planner (BRouter on a Raspberry Pi). Plan rides with plan_route "
                "(profiles: path = max dedicated bike paths, road, gravel, mtb), then give the user the share_url (interactive map page) and, "
                "when useful, the preview image. Report distance in miles and climbing in feet, plus the % on bike paths vs roads vs gravel. "
                "To force a specific path or road, add a via waypoint on it. Share links are public but unlisted.")

class StripPrefix:
    def __init__(self, a): self.a = a
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and PREFIX:
            p = scope["path"]
            if p == PREFIX or p.startswith(PREFIX + "/"):
                scope = dict(scope); scope["path"] = p[len(PREFIX):] or "/"; scope["raw_path"] = scope["path"].encode()
        await self.a(scope, receive, send)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s"); log = logging.getLogger("activepath")

@app.middleware("http")
async def sec_headers(request, call_next):
    r = await call_next(request)
    log.info("%s %s -> %s", request.method, request.url.path, r.status_code)   # never log bodies or query strings
    r.headers["X-Frame-Options"] = "DENY"; r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["Cache-Control"] = r.headers.get("Cache-Control", "no-store")
    return r

def err(code, desc, status=400): return JSONResponse({"error": code, "error_description": desc}, status_code=status)
def b64u(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()
def redirect_ok(uri):
    try: u = urlparse(uri)
    except Exception: return False
    if u.fragment: return False
    if u.scheme == "https" and u.hostname in ALLOWED_REDIRECT_HOSTS: return True
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1")

PRM = {"resource": RESOURCE, "authorization_servers": [ISSUER], "scopes_supported": SCOPES, "bearer_methods_supported": ["header"]}
ASM = {"issuer": ISSUER, "authorization_endpoint": ISSUER+"/authorize", "token_endpoint": ISSUER+"/token", "registration_endpoint": ISSUER+"/register",
       "revocation_endpoint": ISSUER+"/revoke", "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
       "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"], "scopes_supported": SCOPES,
       "authorization_response_iss_parameter_supported": True, "client_id_metadata_document_supported": False}
@app.get("/.well-known/oauth-protected-resource")
@app.get("/.well-known/oauth-protected-resource/mcp")
@app.get("/.well-known/oauth-protected-resource" + PREFIX + "/mcp")
@app.get("/.well-known/oauth-protected-resource" + PREFIX)
def prm(): return PRM
@app.get("/.well-known/oauth-authorization-server")
@app.get("/.well-known/oauth-authorization-server/mcp")
@app.get("/.well-known/oauth-authorization-server" + PREFIX)
@app.get("/.well-known/openid-configuration")
@app.get("/.well-known/openid-configuration" + PREFIX)
def asm(): return ASM

@app.post("/register")
async def register(request: Request):
    try: body = await request.json()
    except Exception: return err("invalid_client_metadata", "bad json")
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) and redirect_ok(u) for u in uris):
        return err("invalid_redirect_uri", "redirect_uri host not allowed")
    c = db()
    c.execute("DELETE FROM clients WHERE created < ? AND client_id NOT IN (SELECT client_id FROM tokens)", (now()-86400,))
    if c.execute("SELECT COUNT(*) FROM clients").fetchone()[0] >= 50: return err("invalid_client_metadata", "too many clients", 429)
    cid = "ap-" + secrets.token_urlsafe(16); name = str(body.get("client_name", "client"))[:80]
    c.execute("INSERT INTO clients VALUES(?,?,?,?)", (cid, name, json.dumps(uris), now())); c.commit()
    return JSONResponse({"client_id": cid, "client_id_issued_at": now(), "client_name": name, "redirect_uris": uris,
        "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}, status_code=201)

PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>activepath access</title>
<style>:root{color-scheme:light dark}body{font:16px system-ui;max-width:28rem;margin:12vh auto;padding:0 16px}button{font:inherit;padding:.7rem 1rem;width:100%%;margin-top:1rem;border-radius:10px;border:0;background:#2563eb;color:#fff}label{display:block;margin:.4rem 0}#m{margin-top:1rem;color:#b91c1c}</style>
<h2>%(title)s</h2>%(body)s<div id=m></div>
<script>
const b2u=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\\+/g,'-').replace(/\\//g,'_').replace(/=+$/,'');
const u2b=s=>{s=s.replace(/-/g,'+').replace(/_/g,'/');while(s.length%%4)s+='=';return Uint8Array.from(atob(s),c=>c.charCodeAt(0)).buffer};
const m=t=>document.getElementById('m').textContent=t;
async function post(u,o){const r=await fetch(u,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(o)});const j=await r.json();if(!r.ok)throw new Error(j.error_description||j.error||r.status);return j}
%(js)s</script>"""
def page(title, body, js): return HTMLResponse(PAGE % {"title": title, "body": body, "js": js})
LABEL = {"activepath": "plan, save, share and delete bike routes"}

@app.get("/authorize")
def authorize(request: Request):
    q = request.query_params; c = db()
    cl = c.execute("SELECT * FROM clients WHERE client_id=?", (q.get("client_id", ""),)).fetchone()
    ru = q.get("redirect_uri", "")
    if not cl or ru not in json.loads(cl["redirect_uris"]): return HTMLResponse("Unknown client or redirect URI.", status_code=400)
    def bounce(e): return Response(status_code=302, headers={"Location": ru + ("&" if "?" in ru else "?") + urlencode({"error": e, "state": q.get("state", ""), "iss": ISSUER})})
    if q.get("response_type") != "code" or q.get("code_challenge_method") != "S256" or not q.get("code_challenge"): return bounce("invalid_request")
    res = (q.get("resource") or "").rstrip("/")
    if res and res != RESOURCE: return bounce("invalid_target")
    req = [s for s in (q.get("scope") or " ".join(SCOPES)).split() if s in SCOPES] or SCOPES
    if not c.execute("SELECT 1 FROM credentials").fetchone(): return HTMLResponse("No passkey enrolled yet.", status_code=400)
    txn = secrets.token_urlsafe(24)
    PENDING[txn] = {"client_id": cl["client_id"], "redirect_uri": ru, "challenge": q["code_challenge"], "state": q.get("state", ""), "exp": now()+600}
    boxes = "".join(f'<label><input type=checkbox name=s value="{s}" {"checked" if s in req else ""}> {LABEL[s]}</label>' for s in SCOPES)
    body = f'<p><b>{cl["name"].replace("<","")}</b> wants access to activepath, your bike route planner.</p>{boxes}<button id=go>Approve with passkey</button>'
    js = f"""document.getElementById('go').onclick=async()=>{{try{{
const o=await post('webauthn/auth/options',{{txn:{json.dumps(txn)}}});
o.challenge=u2b(o.challenge);(o.allowCredentials||[]).forEach(a=>a.id=u2b(a.id));
const cr=await navigator.credentials.get({{publicKey:o}});
const j={{id:cr.id,rawId:b2u(cr.rawId),type:cr.type,response:{{authenticatorData:b2u(cr.response.authenticatorData),clientDataJSON:b2u(cr.response.clientDataJSON),signature:b2u(cr.response.signature),userHandle:cr.response.userHandle?b2u(cr.response.userHandle):null}},clientExtensionResults:{{}}}};
const s=[...document.querySelectorAll('input[name=s]:checked')].map(x=>x.value);
const r=await post('webauthn/auth/verify',{{txn:{json.dumps(txn)},credential:j,scopes:s}});location=r.redirect}}catch(e){{m(e.message)}}}}"""
    return page("Approve activepath access", body, js)

def _creds(c): return c.execute("SELECT * FROM credentials").fetchall()

@app.post("/webauthn/auth/options")
async def auth_options(request: Request):
    t = (await request.json()).get("txn"); p = PENDING.get(t)
    if not p or p["exp"] < now(): return err("invalid_request", "expired")
    opts = generate_authentication_options(rp_id=RP_ID, user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(r["id"])) for r in _creds(db())])
    CHALLENGES[t] = opts.challenge
    return JSONResponse(json.loads(options_to_json(opts)))

@app.post("/webauthn/auth/verify")
async def auth_verify(request: Request):
    b = await request.json(); t = b.get("txn"); p = PENDING.get(t); ch = CHALLENGES.pop(t, None)
    if not p or not ch or p["exp"] < now(): return err("invalid_request", "expired")
    c = db(); cred = c.execute("SELECT * FROM credentials WHERE id=?", (b["credential"].get("id", ""),)).fetchone()
    if not cred: return err("access_denied", "unknown passkey", 403)
    try:
        v = verify_authentication_response(credential=json.dumps(b["credential"]), expected_challenge=ch, expected_rp_id=RP_ID, expected_origin=ORIGINS,
            credential_public_key=base64url_to_bytes(cred["public_key"]), credential_current_sign_count=cred["sign_count"], require_user_verification=True)
    except Exception: return err("access_denied", "passkey check failed", 403)
    PENDING.pop(t, None)
    c.execute("UPDATE credentials SET sign_count=? WHERE id=?", (v.new_sign_count, cred["id"]))
    scope = " ".join(s for s in SCOPES if s in b.get("scopes", []))
    if not scope: return err("access_denied", "no scope selected", 403)
    code = secrets.token_urlsafe(32)
    c.execute("INSERT INTO codes(hash,client_id,redirect_uri,challenge,scope,expires) VALUES(?,?,?,?,?,?)", (h(code), p["client_id"], p["redirect_uri"], p["challenge"], scope, now()+CODE_TTL)); c.commit()
    ru = p["redirect_uri"]
    return {"redirect": ru + ("&" if "?" in ru else "?") + urlencode({"code": code, "state": p["state"], "iss": ISSUER})}

def _issue(c, client_id, scope, family):
    a, r = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    c.execute("INSERT INTO tokens(hash,kind,client_id,scope,expires,family,created) VALUES(?,?,?,?,?,?,?)", (h(a), "access", client_id, scope, now()+ACCESS_TTL, family, now()))
    c.execute("INSERT INTO tokens(hash,kind,client_id,scope,expires,family,created) VALUES(?,?,?,?,?,?,?)", (h(r), "refresh", client_id, scope, now()+REFRESH_TTL, family, now()))
    c.commit()
    return {"access_token": a, "token_type": "Bearer", "expires_in": ACCESS_TTL, "refresh_token": r, "scope": scope}

@app.post("/token")
async def token(request: Request):
    f = await request.form(); c = db(); gt = f.get("grant_type")
    if gt == "authorization_code":
        code = f.get("code", ""); row = c.execute("SELECT * FROM codes WHERE hash=?", (h(code),)).fetchone()
        if not row: return err("invalid_grant", "bad code")
        if row["used"]:
            c.execute("UPDATE tokens SET revoked=1 WHERE family=?", (h(code),)); c.commit(); return err("invalid_grant", "code reused")
        c.execute("UPDATE codes SET used=1 WHERE hash=?", (h(code),)); c.commit()
        ver = f.get("code_verifier", "")
        ok = (row["expires"] >= now() and row["client_id"] == f.get("client_id") and row["redirect_uri"] == f.get("redirect_uri")
              and b64u(hashlib.sha256(ver.encode()).digest()) == row["challenge"] and 43 <= len(ver) <= 128)
        if not ok: return err("invalid_grant", "verification failed")
        return _issue(c, row["client_id"], row["scope"], h(code))
    if gt == "refresh_token":
        row = c.execute("SELECT * FROM tokens WHERE hash=? AND kind='refresh'", (h(f.get("refresh_token", "")),)).fetchone()
        if not row or row["client_id"] != f.get("client_id"): return err("invalid_grant", "bad refresh token")
        if row["revoked"] or row["used"]:
            c.execute("UPDATE tokens SET revoked=1 WHERE family=?", (row["family"],)); c.commit(); return err("invalid_grant", "refresh token reuse")
        if row["expires"] < now(): return err("invalid_grant", "expired")
        c.execute("UPDATE tokens SET used=1 WHERE hash=?", (row["hash"],)); c.commit()
        return _issue(c, row["client_id"], row["scope"], row["family"])
    return err("unsupported_grant_type", gt or "")

@app.post("/revoke")
async def revoke(request: Request):
    f = await request.form(); c = db(); row = c.execute("SELECT family FROM tokens WHERE hash=?", (h(f.get("token", "")),)).fetchone()
    if row: c.execute("UPDATE tokens SET revoked=1 WHERE family=?", (row["family"],)); c.commit()
    return Response(status_code=200)

def _enroll_ok(c, code):
    r = c.execute("SELECT * FROM enroll WHERE hash=?", (h(code or ""),)).fetchone()
    return r if r and r["expires"] >= now() and r["attempts"] < 5 else None

@app.get("/enroll")
def enroll_page(code: str = ""):
    if not _enroll_ok(db(), code): return HTMLResponse("Invalid or expired code.", status_code=403)
    js = f"""document.getElementById('go').onclick=async()=>{{try{{
const o=await post('webauthn/reg/options',{{code:{json.dumps(code)}}});
o.challenge=u2b(o.challenge);o.user.id=u2b(o.user.id);(o.excludeCredentials||[]).forEach(a=>a.id=u2b(a.id));
const cr=await navigator.credentials.create({{publicKey:o}});
const j={{id:cr.id,rawId:b2u(cr.rawId),type:cr.type,response:{{attestationObject:b2u(cr.response.attestationObject),clientDataJSON:b2u(cr.response.clientDataJSON),transports:cr.response.getTransports?cr.response.getTransports():[]}},clientExtensionResults:{{}}}};
await post('webauthn/reg/verify',{{code:{json.dumps(code)},credential:j}});document.body.innerHTML='<h2>Passkey saved. You can close this page.</h2>'}}catch(e){{m(e.message)}}}}"""
    return page("Enroll passkey", "<p>Create a passkey to approve activepath access.</p><button id=go>Create passkey</button>", js)

@app.post("/webauthn/reg/options")
async def reg_options(request: Request):
    code = (await request.json()).get("code"); c = db(); r = _enroll_ok(c, code)
    if not r: return err("access_denied", "bad code", 403)
    uid = meta(c, "user_id") or b64u(secrets.token_bytes(32)); set_meta(c, "user_id", uid)
    opts = generate_registration_options(rp_id=RP_ID, rp_name="activepath", user_id=base64url_to_bytes(uid), user_name="activepath",
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(x["id"])) for x in _creds(c)])
    CHALLENGES["reg:" + h(code)] = opts.challenge
    return JSONResponse(json.loads(options_to_json(opts)))

@app.post("/webauthn/reg/verify")
async def reg_verify(request: Request):
    b = await request.json(); code = b.get("code"); c = db(); r = _enroll_ok(c, code); ch = CHALLENGES.pop("reg:" + h(code or ""), None)
    if not r or not ch: return err("access_denied", "bad code", 403)
    c.execute("UPDATE enroll SET attempts=attempts+1 WHERE hash=?", (r["hash"],)); c.commit()
    try:
        v = verify_registration_response(credential=json.dumps(b["credential"]), expected_challenge=ch, expected_rp_id=RP_ID, expected_origin=ORIGINS, require_user_verification=True)
    except Exception: return err("access_denied", "registration failed", 403)
    c.execute("INSERT OR REPLACE INTO credentials VALUES(?,?,?,?,?)", (bytes_to_base64url(v.credential_id), bytes_to_base64url(v.credential_public_key), v.sign_count, now(), "passkey"))
    c.execute("DELETE FROM enroll WHERE hash=?", (r["hash"],)); c.commit()
    return {"ok": True}

# ---------------- MCP endpoint (stateless, JSON responses) ----------------
def _unauth():
    return Response(status_code=401, headers={"WWW-Authenticate": 'Bearer resource_metadata="%s/.well-known/oauth-protected-resource"' % ISSUER})
def rpc_err(i, code, msg): return {"jsonrpc": "2.0", "id": i, "error": {"code": code, "message": msg}}
def txt(i, s, err=False): return {"jsonrpc": "2.0", "id": i, "result": {"isError": err, "content": [{"type": "text", "text": s}]}}
WRITES = {"plan_route", "compare_profiles", "share_link", "rename_route", "delete_route"}

async def handle(msg, scopes, client_id):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0": return rpc_err(None, -32600, "Invalid request")
    method, i, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if "id" not in msg: return None
    if method == "initialize":
        pv = params.get("protocolVersion"); pv = pv if pv in PROTOCOLS else PROTOCOLS[0]
        return {"jsonrpc": "2.0", "id": i, "result": {"protocolVersion": pv, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "activepath", "version": "1.0.0"}, "instructions": INSTRUCTIONS}}
    if method == "ping": return {"jsonrpc": "2.0", "id": i, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": i, "result": {"tools": [{"name": n, "title": a["title"], "description": d, "inputSchema": s, "annotations": a}
                for n, (a, d, s, fn) in TOOLS.items()]}}
    if method == "tools/call":
        name = params.get("name"); t = TOOLS.get(name)
        if not t: return rpc_err(i, -32602, f"Unknown tool {name}")
        if "activepath" not in scopes: return txt(i, "This connection lacks the activepath permission.", True)
        args = dict(params.get("arguments") or {}); props, req = t[2]["properties"], t[2]["required"]
        bad = [k for k in args if k not in props] + [k for k in req if k not in args]
        if bad: return txt(i, f"Invalid arguments: {sorted(set(bad))} (unknown or missing).", True)
        try:
            out = await asyncio.wait_for(asyncio.to_thread(t[3], args), 170)
            if name in WRITES: audit(name, client_id, json.dumps(args, ensure_ascii=False)[:480])
            if isinstance(out, tuple):
                info, extra = out
                return {"jsonrpc": "2.0", "id": i, "result": {"isError": False, "content": [{"type": "text", "text": json.dumps(info, ensure_ascii=False)}] + extra}}
            return txt(i, json.dumps(out, ensure_ascii=False))
        except ToolError as e: return txt(i, str(e), True)
        except asyncio.TimeoutError: return txt(i, "Timed out (map download or routing took too long). Try again; downloads continue in the background.", True)
        except Exception as e:
            log.exception("tool %s failed", name); return txt(i, f"Internal error ({type(e).__name__}).", True)
    return rpc_err(i, -32601, "Method not found")

@app.api_route("/mcp", methods=["GET", "POST", "DELETE"])
async def mcp(request: Request):
    m = re.match(r"(?i)bearer (\S+)$", request.headers.get("authorization", ""))
    row = db().execute("SELECT * FROM tokens WHERE hash=? AND kind='access'", (h(m.group(1)),)).fetchone() if m else None
    if not row or row["revoked"] or row["expires"] < now(): return _unauth()
    if request.method != "POST": return Response(status_code=405, headers={"Allow": "POST"})
    try: body = await request.json()
    except Exception: return JSONResponse(rpc_err(None, -32700, "Parse error"), status_code=400)
    scopes = row["scope"].split()
    if isinstance(body, list):
        outs = [r for r in [await handle(x, scopes, row["client_id"]) for x in body] if r is not None]
        return JSONResponse(outs) if outs else Response(status_code=202)
    r = await handle(body, scopes, row["client_id"])
    return JSONResponse(r) if r is not None else Response(status_code=202)

# ---------------- Public connector: no login, narrow tools (see open_tools.py) ----------------
import open_tools
def _client_name(request):
    ua = (request.headers.get("user-agent") or "").lower()
    return "claude" if ("claude" in ua or "anthropic" in ua) else "chatgpt" if ("openai" in ua or "chatgpt" in ua) else (ua[:40] or "unknown")

async def handle_public(msg, client):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0": return rpc_err(None, -32600, "Invalid request")
    method, i, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if "id" not in msg: return None
    if method == "initialize":
        pv = params.get("protocolVersion"); pv = pv if pv in PROTOCOLS else PROTOCOLS[0]
        return {"jsonrpc": "2.0", "id": i, "result": {"protocolVersion": pv, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "active-path", "title": "Active Path", "version": "1.0.0"}, "instructions": open_tools.INSTRUCTIONS}}
    if method == "ping": return {"jsonrpc": "2.0", "id": i, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": i, "result": {"tools": [{"name": n, "title": a["title"], "description": d, "inputSchema": s, "annotations": a}
                for n, (a, d, s, fn, lim) in open_tools.PUBLIC.items()]}}
    if method == "tools/call":
        name = params.get("name"); t = open_tools.PUBLIC.get(name)
        if not t: return rpc_err(i, -32602, f"Unknown tool {name}")
        args = dict(params.get("arguments") or {}); props, req = t[2]["properties"], t[2]["required"]
        bad = [k for k in args if k not in props] + [k for k in req if k not in args]
        if bad: return txt(i, f"Invalid arguments: {sorted(set(bad))} (unknown or missing).", True)
        try:
            out = await asyncio.wait_for(asyncio.to_thread(open_tools.call, name, args, client), 170)
            if t[4]: audit("public:" + name, client, json.dumps(args, ensure_ascii=False)[:480])
            if isinstance(out, tuple):
                info, extra = out
                return {"jsonrpc": "2.0", "id": i, "result": {"isError": False, "content": [{"type": "text", "text": json.dumps(info, ensure_ascii=False)}] + extra}}
            return txt(i, json.dumps(out, ensure_ascii=False))
        except ToolError as e: return txt(i, str(e), True)
        except asyncio.TimeoutError: return txt(i, "Timed out. Try again in a minute.", True)
        except Exception as e:
            log.exception("public tool %s failed", name); return txt(i, f"Internal error ({type(e).__name__}).", True)
    return rpc_err(i, -32601, "Method not found")

@app.api_route("/open/mcp", methods=["GET", "POST", "DELETE"])
async def open_mcp(request: Request):
    if request.method != "POST": return Response(status_code=405, headers={"Allow": "POST"})
    if int(request.headers.get("content-length") or 0) > 64_000: return JSONResponse(rpc_err(None, -32600, "Request too large"), status_code=413)
    try: body = await request.json()
    except Exception: return JSONResponse(rpc_err(None, -32700, "Parse error"), status_code=400)
    client = _client_name(request)
    if isinstance(body, list):
        outs = [r for r in [await handle_public(x, client) for x in body[:10]] if r is not None]
        return JSONResponse(outs) if outs else Response(status_code=202)
    r = await handle_public(body, client)
    return JSONResponse(r) if r is not None else Response(status_code=202)

# ---------------- Owner controls for the routes index (rename / delete), passkey sign-in ----------------
import tools as _tools
ADMIN_TTL = 12 * 3600
ADMIN_COOKIE = "ap_admin"
ADMIN_PATH = (PREFIX or "") + "/admin"

def _admin_ok(request, mutating=False):
    tok = request.cookies.get(ADMIN_COOKIE, "")
    row = db().execute("SELECT * FROM tokens WHERE hash=? AND kind='admin'", (h(tok),)).fetchone() if tok else None
    if not row or row["revoked"] or row["expires"] < now(): return False
    if mutating:  # CSRF: SameSite=Strict cookie + same-origin + custom header
        if request.headers.get("x-requested-with") != "activepath": return False
        o = request.headers.get("origin")
        if o and o.rstrip("/") not in [x.rstrip("/") for x in ORIGINS]: return False
    return True

@app.post("/admin/login/options")
async def admin_login_options(request: Request):
    if not _creds(db()): return err("invalid_request", "no passkey enrolled", 400)
    t = secrets.token_urlsafe(24)
    opts = generate_authentication_options(rp_id=RP_ID, user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(r["id"])) for r in _creds(db())])
    CHALLENGES["admin:" + t] = (opts.challenge, now() + 300)
    return JSONResponse({"txn": t, "options": json.loads(options_to_json(opts))})

@app.post("/admin/login/verify")
async def admin_login_verify(request: Request):
    b = await request.json(); got = CHALLENGES.pop("admin:" + str(b.get("txn")), None)
    if not got or got[1] < now(): return err("invalid_request", "expired, try again")
    c = db(); cred = c.execute("SELECT * FROM credentials WHERE id=?", ((b.get("credential") or {}).get("id", ""),)).fetchone()
    if not cred: return err("access_denied", "unknown passkey", 403)
    try:
        v = verify_authentication_response(credential=json.dumps(b["credential"]), expected_challenge=got[0], expected_rp_id=RP_ID, expected_origin=ORIGINS,
            credential_public_key=base64url_to_bytes(cred["public_key"]), credential_current_sign_count=cred["sign_count"], require_user_verification=True)
    except Exception: return err("access_denied", "passkey check failed", 403)
    c.execute("UPDATE credentials SET sign_count=? WHERE id=?", (v.new_sign_count, cred["id"]))
    tok = secrets.token_urlsafe(32)
    c.execute("INSERT INTO tokens(hash,kind,client_id,scope,expires,family,created) VALUES(?,?,?,?,?,?,?)", (h(tok), "admin", "index", "admin", now() + ADMIN_TTL, "admin", now()))
    c.commit(); audit("admin:login", "index", "")
    r = JSONResponse({"ok": True})
    r.set_cookie(ADMIN_COOKIE, tok, max_age=ADMIN_TTL, path=ADMIN_PATH, secure=True, httponly=True, samesite="strict")
    return r

@app.get("/admin/session")
def admin_session(request: Request): return {"owner": _admin_ok(request)}

@app.post("/admin/logout")
def admin_logout(request: Request):
    tok = request.cookies.get(ADMIN_COOKIE, "")
    if tok: c = db(); c.execute("UPDATE tokens SET revoked=1 WHERE hash=? AND kind='admin'", (h(tok),)); c.commit()
    r = JSONResponse({"ok": True}); r.delete_cookie(ADMIN_COOKIE, path=ADMIN_PATH); return r

@app.post("/admin/routes/{rid}/rename")
async def admin_rename(rid: str, request: Request):
    if not _admin_ok(request, True): return err("access_denied", "sign in again", 403)
    name = str((await request.json()).get("name") or "").strip()
    if not name: return err("invalid_request", "Enter a name.")
    try: out = await asyncio.to_thread(_tools.rename_route, {"route_id": rid, "name": name[:120]})
    except ToolError as e: return err("invalid_request", str(e), 404)
    audit("admin:rename", "index", json.dumps({"route_id": rid, "name": name[:120]})); return {"ok": True, "name": name[:120], **{k: out[k] for k in ("share_url",)}}

@app.post("/admin/routes/{rid}/delete")
async def admin_delete(rid: str, request: Request):
    if not _admin_ok(request, True): return err("access_denied", "sign in again", 403)
    try: await asyncio.to_thread(_tools.delete_route, {"route_id": rid})
    except ToolError as e: return err("invalid_request", str(e), 404)
    audit("admin:delete", "index", rid); return {"ok": True}

@app.get("/healthz")
def healthz(): return {"ok": True}

app.add_middleware(StripPrefix)
