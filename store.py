"""OAuth state for the activepath connector (sqlite, 0600). Holds only hashes of codes/tokens and passkey public keys."""
import os, sqlite3, hashlib, time, secrets
DB = os.environ.get("ACTIVEPATH_AUTH_DB", os.path.expanduser("~/.local/share/activepath/auth.db"))
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS credentials(id TEXT PRIMARY KEY, public_key TEXT, sign_count INT, created INT, label TEXT);
CREATE TABLE IF NOT EXISTS clients(client_id TEXT PRIMARY KEY, name TEXT, redirect_uris TEXT, created INT);
CREATE TABLE IF NOT EXISTS codes(hash TEXT PRIMARY KEY, client_id TEXT, redirect_uri TEXT, challenge TEXT, scope TEXT, expires INT, used INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS tokens(hash TEXT PRIMARY KEY, kind TEXT, client_id TEXT, scope TEXT, expires INT, revoked INT DEFAULT 0, used INT DEFAULT 0, family TEXT, created INT);
CREATE TABLE IF NOT EXISTS enroll(hash TEXT PRIMARY KEY, expires INT, attempts INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit(ts INT, tool TEXT, client_id TEXT, detail TEXT);
"""
def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=10); c.row_factory = sqlite3.Row; c.executescript(SCHEMA)
    try: os.chmod(DB, 0o600)
    except OSError: pass
    return c
def h(x): return hashlib.sha256(x.encode()).hexdigest()
def now(): return int(time.time())
def meta(c, k, default=None):
    r = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone(); return r["v"] if r else default
def set_meta(c, k, v): c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, v)); c.commit()
def new_enroll_code(minutes=15):
    c = db(); code = secrets.token_urlsafe(24)
    c.execute("INSERT INTO enroll(hash,expires) VALUES(?,?)", (h(code), now()+minutes*60)); c.commit(); return code
def audit(tool, client_id, detail):
    c = db(); c.execute("INSERT INTO audit VALUES(?,?,?,?)", (now(), tool, client_id, detail[:500])); c.commit()
