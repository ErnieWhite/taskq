#!/bin/sh
# Daily backup (add to cron): 0 3 * * * /opt/taskq/backup.sh
mkdir -p /var/backups/taskq
sqlite3 /var/lib/taskq/taskq.db ".backup /var/backups/taskq/taskq-$(date +%F).db"
find /var/backups/taskq -name '*.db' -mtime +30 -delete
