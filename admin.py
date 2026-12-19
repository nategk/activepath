"""Admin CLI (run on the Pi): status | enroll | import-passkeys | audit | revoke-all | revoke-client ID | remove-credential ID"""
import sys, os, time, sqlite3
from store import db, new_enroll_code, now
c = db(); a = sys.argv[1:] or ["status"]
if a[0] == "enroll":
    print(f"{os.environ.get('ACTIVEPATH_ISSUER', 'https://HOST/activepath')}/enroll?code={new_enroll_code()}\n(single use, expires in 15 minutes)")
elif a[0] == "import-passkeys":
    # Reuse passkey(s) already enrolled by another service on the same host (same RP ID) that uses this schema. Copies public keys only.
    if len(a) < 2: sys.exit("usage: import-passkeys /path/to/other/auth.db")
    src = os.path.expanduser(a[1])
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True); n = 0
    for row in s.execute("SELECT id, public_key, sign_count, created, label FROM credentials"):
        c.execute("INSERT OR IGNORE INTO credentials VALUES(?,?,?,?,?)", row); n += 1
    c.commit(); print(f"imported {n} passkey public key(s)")
elif a[0] == "status":
    print("passkeys:", [(r["id"][:10] + "...", r["label"]) for r in c.execute("SELECT * FROM credentials")])
    for r in c.execute("SELECT c.client_id, c.name, (SELECT COUNT(*) FROM tokens t WHERE t.client_id=c.client_id AND t.kind='access' AND t.revoked=0 AND t.expires>?) live FROM clients c", (now(),)): print(dict(r))
elif a[0] == "audit":
    for r in c.execute("SELECT * FROM audit ORDER BY ts DESC LIMIT 30"): print(time.strftime("%F %T", time.localtime(r["ts"])), r["tool"], r["detail"][:160])
elif a[0] == "revoke-client": c.execute("UPDATE tokens SET revoked=1 WHERE client_id=?", (a[1],)); c.execute("DELETE FROM clients WHERE client_id=?", (a[1],)); c.commit(); print("revoked")
elif a[0] == "revoke-all": c.execute("UPDATE tokens SET revoked=1"); c.commit(); print("all tokens revoked")
elif a[0] == "remove-credential": c.execute("DELETE FROM credentials WHERE id LIKE ?", (a[1] + "%",)); c.commit(); print("removed")
else: print(__doc__)
