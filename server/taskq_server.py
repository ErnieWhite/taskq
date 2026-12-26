#!/usr/bin/env python3
"""taskq server - a FIFO task queue with a JSON/HTTP API.

Standard library only (Python 3.9+). Data lives in SQLite.
Run behind a TLS reverse proxy (e.g. Caddy) when exposed to the internet.

  python3 taskq_server.py token-create --name laptop   # prints a new token once
  python3 taskq_server.py token-list
  python3 taskq_server.py token-revoke --name laptop
  python3 taskq_server.py serve --host 127.0.0.1 --port 8765
"""
import argparse, hashlib, json, os, re, secrets, sqlite3, sys, threading, time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB_PATH = os.environ.get("TASKQ_DB", os.path.expanduser("~/.local/share/taskq/taskq.db"))
LOCK = threading.Lock()
MAX_BODY = 64 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  position INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_tasks_pos ON tasks(position);
CREATE TABLE IF NOT EXISTS done(
  id INTEGER PRIMARY KEY, title TEXT, notes TEXT, created_at TEXT, done_at TEXT);
CREATE TABLE IF NOT EXISTS tokens(
  name TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
  last_used TEXT);
"""

def now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")
def h(tok): return hashlib.sha256(tok.encode()).hexdigest()

def db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(DB_PATH, isolation_level=None, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    return c

CONN = None

def rows(sql, *a): return [dict(r) for r in CONN.execute(sql, a)]
def ordered(): return rows("SELECT id,title,notes,position,created_at,updated_at FROM tasks ORDER BY position")

def renumber(ids):
    for i, tid in enumerate(ids):
        CONN.execute("UPDATE tasks SET position=? WHERE id=?", (i, tid))

def with_pos(tasks):
    for i, t in enumerate(tasks): t["position"] = i + 1   # 1-based for humans
    return tasks

def get_task(tid):
    for t in with_pos(ordered()):
        if t["id"] == tid: return t
    return None

# ---------------- operations (all run under LOCK inside a transaction) ----------
def op_add(title, notes="", front=False, position=None):
    ids = [t["id"] for t in ordered()]
    ts = now()
    cur = CONN.execute("INSERT INTO tasks(title,notes,position,created_at,updated_at) VALUES(?,?,?,?,?)",
                       (title, notes, len(ids), ts, ts))
    new = cur.lastrowid
    if front: ids.insert(0, new)
    elif position: ids.insert(max(0, min(len(ids), position - 1)), new)
    else: ids.append(new)
    renumber(ids)
    return get_task(new)

def op_move(tid, position=None, where=None):
    ids = [t["id"] for t in ordered()]
    if tid not in ids: return None
    ids.remove(tid)
    if where == "front": idx = 0
    elif where == "back": idx = len(ids)
    elif where == "up": idx = max(0, get_task(tid)["position"] - 2)
    elif where == "down": idx = min(len(ids), get_task(tid)["position"])
    else: idx = max(0, min(len(ids), int(position) - 1))
    ids.insert(idx, tid)
    renumber(ids)
    CONN.execute("UPDATE tasks SET updated_at=? WHERE id=?", (now(), tid))
    return get_task(tid)

def op_remove(tid, done=False):
    t = get_task(tid)
    if not t: return None
    if done:
        CONN.execute("INSERT OR REPLACE INTO done VALUES(?,?,?,?,?)",
                     (t["id"], t["title"], t["notes"], t["created_at"], now()))
    CONN.execute("DELETE FROM tasks WHERE id=?", (tid,))
    renumber([x["id"] for x in ordered()])
    return t

def op_update(tid, title=None, notes=None):
    if not get_task(tid): return None
    if title is not None: CONN.execute("UPDATE tasks SET title=? WHERE id=?", (title, tid))
    if notes is not None: CONN.execute("UPDATE tasks SET notes=? WHERE id=?", (notes, tid))
    CONN.execute("UPDATE tasks SET updated_at=? WHERE id=?", (now(), tid))
    return get_task(tid)

# ---------------- HTTP ----------------
class ApiError(Exception):
    def __init__(self, status, msg): self.status, self.msg = status, msg

FAILS = {}  # ip -> [timestamps] simple brute-force throttle

class Handler(BaseHTTPRequestHandler):
    server_version = "taskq/1.0"

    def log_message(self, fmt, *a):
        sys.stderr.write("%s %s %s\n" % (now(), self.client_ip(), fmt % a))

    def client_ip(self):
        return self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()

    def send(self, status, obj=None):
        body = b"" if obj is None else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body: self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY: raise ApiError(413, "body too large")
        if not n: return {}
        try: data = json.loads(self.rfile.read(n))
        except Exception: raise ApiError(400, "invalid JSON")
        if not isinstance(data, dict): raise ApiError(400, "expected JSON object")
        return data

    def auth(self):
        ip = self.client_ip()
        recent = [t for t in FAILS.get(ip, []) if t > time.time() - 300]
        FAILS[ip] = recent
        if len(recent) >= 10: raise ApiError(429, "too many failed attempts, wait 5 minutes")
        m = re.match(r"Bearer\s+(\S+)$", self.headers.get("Authorization", ""))
        if m:
            row = CONN.execute("SELECT name FROM tokens WHERE token_hash=?", (h(m.group(1)),)).fetchone()
            if row:
                CONN.execute("UPDATE tokens SET last_used=? WHERE name=?", (now(), row["name"]))
                return row["name"]
        recent.append(time.time())
        raise ApiError(401, "missing or invalid token")

    def handle_any(self, method):
        try:
            path = self.path.split("?")[0].rstrip("/")
            if method == "GET" and path == "/v1/health":
                return self.send(200, {"ok": True})
            self.auth()
            data = self.body() if method in ("POST", "PATCH", "PUT") else {}
            with LOCK:
                CONN.execute("BEGIN IMMEDIATE")
                try:
                    status, out = self.route(method, path, data)
                    CONN.execute("COMMIT")
                except Exception:
                    CONN.execute("ROLLBACK"); raise
            self.send(status, out)
        except ApiError as e:
            self.send(e.status, {"error": e.msg})
        except Exception as e:
            self.log_message("ERROR %r", e)
            self.send(500, {"error": "internal error"})

    def route(self, method, path, d):
        m = re.fullmatch(r"/v1/tasks/(\d+)(/move)?", path)
        tid = int(m.group(1)) if m else None
        if path == "/v1/tasks" and method == "GET":
            return 200, {"tasks": with_pos(ordered())}
        if path == "/v1/tasks" and method == "POST":
            title = str(d.get("title", "")).strip()
            if not title or len(title) > 500: raise ApiError(400, "title required (max 500 chars)")
            pos = d.get("position")
            if pos is not None and (not isinstance(pos, int) or pos < 1): raise ApiError(400, "position must be >= 1")
            return 201, op_add(title, str(d.get("notes", "")), bool(d.get("front")), pos)
        if path == "/v1/tasks/front" and method == "GET":
            t = with_pos(ordered())
            return 200, {"task": t[0] if t else None, "count": len(t)}
        if path == "/v1/tasks/front/done" and method == "POST":
            t = ordered()
            if not t: raise ApiError(404, "queue is empty")
            return 200, op_remove(t[0]["id"], done=True)
        if path == "/v1/done" and method == "GET":
            return 200, {"done": rows("SELECT * FROM done ORDER BY done_at DESC LIMIT 50")}
        if tid is not None and not m.group(2):
            if method == "GET": t = get_task(tid)
            elif method == "PATCH":
                t = op_update(tid, d.get("title"), d.get("notes"))
            elif method == "DELETE":
                t = op_remove(tid, done=self.path.endswith("?done=1"))
            else: raise ApiError(405, "method not allowed")
            if not t: raise ApiError(404, "task not found")
            return 200, t
        if tid is not None and m.group(2) and method == "POST":
            where, pos = d.get("where"), d.get("position")
            if where not in (None, "front", "back", "up", "down"): raise ApiError(400, "bad 'where'")
            if where is None and (not isinstance(pos, int) or pos < 1): raise ApiError(400, "need 'position' (>=1) or 'where'")
            t = op_move(tid, pos, where)
            if not t: raise ApiError(404, "task not found")
            return 200, t
        raise ApiError(404, "not found")

    def do_GET(self): self.handle_any("GET")
    def do_POST(self): self.handle_any("POST")
    def do_PATCH(self): self.handle_any("PATCH")
    def do_DELETE(self): self.handle_any("DELETE")

def main():
    global CONN
    p = argparse.ArgumentParser(description="taskq server")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve"); s.add_argument("--host", default="127.0.0.1"); s.add_argument("--port", type=int, default=8765)
    for n in ("token-create", "token-revoke"):
        sub.add_parser(n).add_argument("--name", required=True)
    sub.add_parser("token-list")
    a = p.parse_args()
    CONN = db()
    if a.cmd == "token-create":
        tok = "tq_" + secrets.token_urlsafe(32)
        try: CONN.execute("INSERT INTO tokens(name,token_hash,created_at) VALUES(?,?,?)", (a.name, h(tok), now()))
        except sqlite3.IntegrityError: sys.exit("a token with that name already exists")
        print(tok); print("Save this now - it cannot be shown again.", file=sys.stderr)
    elif a.cmd == "token-revoke":
        n = CONN.execute("DELETE FROM tokens WHERE name=?", (a.name,)).rowcount
        print("revoked" if n else "no such token")
    elif a.cmd == "token-list":
        for r in CONN.execute("SELECT name,created_at,last_used FROM tokens"): print(dict(r))
    else:
        print(f"taskq listening on {a.host}:{a.port}  db={DB_PATH}", file=sys.stderr)
        ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()

if __name__ == "__main__": main()
