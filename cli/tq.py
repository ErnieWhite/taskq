#!/usr/bin/env python3
"""tq - command-line client for taskq. Standard library only.

Config: ~/.config/taskq/config.json  {"url": "https://tasks.example.com", "token": "tq_..."}
or env vars TASKQ_URL / TASKQ_TOKEN (env wins). Run `tq login` to create the config.
"""
import argparse, getpass, json, os, sys, urllib.request, urllib.error

CFG = os.path.expanduser("~/.config/taskq/config.json")

def load_cfg():
    c = {}
    if os.path.exists(CFG):
        with open(CFG) as f: c = json.load(f)
    c["url"] = os.environ.get("TASKQ_URL", c.get("url", "http://127.0.0.1:8765")).rstrip("/")
    c["token"] = os.environ.get("TASKQ_TOKEN", c.get("token", ""))
    return c

def api(method, path, body=None):
    c = load_cfg()
    req = urllib.request.Request(c["url"] + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + c["token"], "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r: return json.loads(r.read() or "null")
    except urllib.error.HTTPError as e:
        try: msg = json.loads(e.read()).get("error")
        except Exception: msg = e.reason
        sys.exit(f"error ({e.code}): {msg}")
    except urllib.error.URLError as e:
        sys.exit(f"cannot reach server at {c['url']}: {e.reason}")

def show(t, verbose=False):
    print(f"{t['position']:>3}. [#{t['id']}] {t['title']}")
    if verbose and t.get("notes"): print("       " + t["notes"].replace("\n", "\n       "))

def main():
    p = argparse.ArgumentParser(prog="tq", description="FIFO task queue client")
    p.add_argument("--json", action="store_true", help="raw JSON output (for scripting)")
    s = p.add_subparsers(dest="cmd")
    s.add_parser("next", help="show the task at the front (default)")
    l = s.add_parser("ls", help="list all tasks in order"); l.add_argument("-v", action="store_true")
    a = s.add_parser("add", help="add to the back (or --front / --at N)")
    a.add_argument("title", nargs="+"); a.add_argument("-n", "--notes", default="")
    g = a.add_mutually_exclusive_group(); g.add_argument("-f", "--front", action="store_true"); g.add_argument("--at", type=int)
    s.add_parser("push", help="add to the FRONT").add_argument("title", nargs="+")
    s.add_parser("done", help="complete the front task (or a given id)").add_argument("id", type=int, nargs="?")
    s.add_parser("rm", help="remove any task by id").add_argument("id", type=int)
    m = s.add_parser("mv", help="move: tq mv ID POS | top | bottom | up | down")
    m.add_argument("id", type=int); m.add_argument("to")
    e = s.add_parser("edit", help="change title/notes"); e.add_argument("id", type=int)
    e.add_argument("-t", "--title"); e.add_argument("-n", "--notes")
    s.add_parser("show").add_argument("id", type=int)
    s.add_parser("history", help="recently completed tasks")
    s.add_parser("login", help="save server URL and token")
    s.add_parser("ping", help="check server connection")
    x = p.parse_args()
    cmd = x.cmd or "next"
    out = None

    if cmd == "login":
        url = input("Server URL: ").strip(); tok = getpass.getpass("Token: ").strip()
        os.makedirs(os.path.dirname(CFG), exist_ok=True)
        fd = os.open(CFG, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f: json.dump({"url": url, "token": tok}, f)
        print("saved to", CFG); return
    if cmd == "ping":
        out = api("GET", "/v1/health"); api("GET", "/v1/tasks/front"); print("ok - connected and authorized"); return
    if cmd == "next":
        out = api("GET", "/v1/tasks/front")
        if not x.json:
            if out["task"]: show(out["task"], True); print(f"     ({out['count']} in queue)")
            else: print("queue is empty")
    elif cmd == "ls":
        out = api("GET", "/v1/tasks")
        if not x.json:
            for t in out["tasks"]: show(t, x.v)
            if not out["tasks"]: print("queue is empty")
    elif cmd in ("add", "push"):
        body = {"title": " ".join(x.title), "notes": getattr(x, "notes", ""),
                "front": cmd == "push" or x.front}
        if cmd == "add" and x.at: body["position"] = x.at
        out = api("POST", "/v1/tasks", body)
        if not x.json: print("added:"); show(out)
    elif cmd == "done":
        out = api("DELETE", f"/v1/tasks/{x.id}?done=1") if x.id else api("POST", "/v1/tasks/front/done")
        if not x.json:
            print("done:", out["title"]); nxt = api("GET", "/v1/tasks/front")["task"]
            print("next:", nxt["title"] if nxt else "(queue empty)")
    elif cmd == "rm":
        out = api("DELETE", f"/v1/tasks/{x.id}")
        if not x.json: print("removed:", out["title"])
    elif cmd == "mv":
        alias = {"top": "front", "front": "front", "bottom": "back", "back": "back", "up": "up", "down": "down"}
        body = {"where": alias[x.to]} if x.to in alias else {"position": int(x.to)} if x.to.isdigit() else sys.exit("mv target must be a number or top/bottom/up/down")
        out = api("POST", f"/v1/tasks/{x.id}/move", body)
        if not x.json: print("moved:"); show(out)
    elif cmd == "edit":
        out = api("PATCH", f"/v1/tasks/{x.id}", {k: v for k, v in (("title", x.title), ("notes", x.notes)) if v is not None})
        if not x.json: show(out, True)
    elif cmd == "show":
        out = api("GET", f"/v1/tasks/{x.id}")
        if not x.json: show(out, True); print(f"       created {out['created_at']}")
    elif cmd == "history":
        out = api("GET", "/v1/done")
        if not x.json:
            for t in out["done"]: print(f"{t['done_at']}  {t['title']}")
    if x.json: print(json.dumps(out, indent=2))

if __name__ == "__main__": main()
