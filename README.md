# taskq — a FIFO task queue you can reach from anywhere

## Design
- **Client/server.** One server owns the list; every client (CLI now; TUI, GUI, web later) talks to the same JSON API over HTTPS. That's what makes "multiple client styles" and "access from anywhere" work.
- **Python 3.9+, standard library only.** No installs on server or clients. SQLite storage (one file, easy backups).
- **Security:** bearer tokens (one per device, stored hashed, revocable), HTTPS via Caddy, failed-login throttling, server binds to localhost only.

## API (all need `Authorization: Bearer <token>` except health)
| Method | Path | Purpose |
|---|---|---|
| GET | /v1/health | liveness |
| GET | /v1/tasks | full ordered list |
| GET | /v1/tasks/front | front task + count |
| POST | /v1/tasks | add `{title, notes?, front?, position?}` |
| POST | /v1/tasks/front/done | complete front task |
| GET/PATCH/DELETE | /v1/tasks/{id} | view / edit / remove (`?done=1` logs to history) |
| POST | /v1/tasks/{id}/move | `{position: N}` or `{where: front|back|up|down}` |
| GET | /v1/done | last 50 completed |

## Quick start (local)
    python3 server/taskq_server.py token-create --name laptop   # copy the token
    python3 server/taskq_server.py serve
    python3 cli/tq.py login      # URL http://127.0.0.1:8765 + token

## CLI
    tq                 show front task
    tq ls [-v]         list all
    tq add Title [-n notes] [--front | --at N]
    tq push Title      add to front
    tq done [ID]       complete front (or ID)
    tq rm ID           remove
    tq mv ID 3|top|bottom|up|down
    tq edit ID -t "new title" -n "notes"
    tq show ID | history | ping | --json <cmd>
Tip: `alias tq='python3 /path/to/tq.py'` (or copy to ~/bin/tq).

## Put it online (cheap VPS, e.g. $5/mo Ubuntu)
1. Point a domain (e.g. tasks.yourname.com) at the VPS.
2. `sudo useradd -r taskq; sudo mkdir /opt/taskq; sudo cp server/taskq_server.py deploy/backup.sh /opt/taskq/`
3. `sudo cp deploy/taskq.service /etc/systemd/system/ && sudo systemctl enable --now taskq`
4. Install Caddy, edit deploy/Caddyfile with your domain, copy to /etc/caddy/Caddyfile, `sudo systemctl reload caddy`.
5. Create a token per device: `sudo -u taskq TASKQ_DB=/var/lib/taskq/taskq.db python3 /opt/taskq/taskq_server.py token-create --name phone`
6. Firewall: allow only 22, 80, 443. Add backup.sh to cron.
Alternative with no open ports: run at home and use Tailscale (private network) instead of a domain + Caddy.

## Roadmap for other clients
- **TUI:** Python + Textual, calls the same API.
- **GUI:** a desktop wrapper around the web client, or a native app.
- **Web:** small static page served by Caddy calling /v1 (add login → session cookie at that point).
