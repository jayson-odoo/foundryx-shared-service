# Runbook: database backups to Google Drive

Shared Service backs up the way Sorento CRM does: root cron on the server runs
`scripts/ops/backup-db.sh` once a night, the dump goes to Google Drive, and nothing stays on the
prod disk.

| | |
|---|---|
| Schedule | 03:20 server time (Sorento CRM runs at 03:00) |
| Drive folder | `gdrive:db-backups/shared` |
| Kept on Drive | 30 days of nightly dumps, the same as Sorento CRM. No separate weekly or monthly set |
| Kept on the server | nothing after a good run. After a failed upload: the newest dump only, in `/var/backups/foundryx-ss-db`, until the next good run |
| Drive sign-in | root's rclone config on the server (`/root/.config/rclone/rclone.conf`), as on the CRM server. Never in the repo |
| Settings | `/etc/foundryx-backup/backup.env` (root, mode 600); every key and default is in the script's header |

The script: `pg_dump` in the `foundryx_ss_db` container, gzip, `gzip -t`, `rclone copy`,
`rclone check` (Drive must hold the same bytes), delete the local file, delete this job's dumps
older than 30 days from Drive. It needs free disk for one compressed dump while it runs.

Exit codes: 0 ok, 2 settings, 3 dump, 4 gzip check, 5 encryption, 6 upload or its check, 7 old
dumps not deleted (tonight's is on Drive), 75 another run is busy. Every code but 0 and 75 pings
Healthchecks.io `/fail` when `HC_BACKUP_URL` is set.

## One-time switch from the old local backups

Before this, the `foundryx_ss_pgbackups` container wrote dumps into
`/opt/foundryx-shared-service/backups`. Run the steps in this order, as root on the server. Nothing
is deleted before step 5, and step 5 deletes only after Drive is proven to hold every file. Do
steps 1 to 3 before the release that contains this change.

### 1. Look (changes nothing)

```bash
cd /opt/foundryx-shared-service
command -v docker rclone flock gzip curl
rclone listremotes                                   # must list gdrive:
rclone about gdrive:                                 # free space on Drive
docker exec foundryx_ss_db psql -U foundryx -d foundryx_service -Atc 'select pg_size_pretty(pg_database_size(current_database()))'
du -sh backups backups/*; df -h /
crontab -l | grep -n backup
```

- `rclone` missing: `apt install rclone`.
- No `gdrive:`: copy `/root/.config/rclone/rclone.conf` from the CRM server (mode 600), or run
  `rclone config`. Never paste the file into a chat, a PR or a ticket.
- `role "foundryx" does not exist`: use the `POSTGRES_USER` / `POSTGRES_DB` repository variables as
  `DB_USER` / `DB_NAME` in step 2.

### 2. Install the script

From a checkout of `main`: `scp scripts/ops/backup-db.sh root@<server>:/root/backup-db.sh`. Then
on the server:

```bash
install -d -m 755 /opt/foundryx-backup
install -d -m 700 /etc/foundryx-backup
install -m 750 /root/backup-db.sh /opt/foundryx-backup/backup-db.sh && rm /root/backup-db.sh
( umask 077; cat > /etc/foundryx-backup/backup.env ) <<'EOF'
DB_USER=foundryx
DB_NAME=foundryx_service
RCLONE_DEST=gdrive:db-backups/shared
RETENTION_DAYS=30
# Healthchecks.io ping URL of the shared-service backup check; empty = no alarm
HC_BACKUP_URL=
EOF
```

A release does not update this copy. When the script changes, repeat the `scp` and `install` lines.

### 3. First backup by hand, then cron

```bash
/opt/foundryx-backup/backup-db.sh; echo "exit=$?"
rclone lsl gdrive:db-backups/shared
F=$(rclone lsf gdrive:db-backups/shared --files-only | grep '^shared_' | sort | tail -n 1)
rclone cat "gdrive:db-backups/shared/$F" | gzip -dc | tail -n 5
```

Go on only when it prints `exit=0`, the new `shared_<stamp>Z.sql.gz` is listed, and the last
command shows `PostgreSQL database dump complete`. Then add the cron line:

```bash
crontab -l > /root/crontab.bak.$(date +%F)
( crontab -l; echo '20 3 * * * umask 077; /opt/foundryx-backup/backup-db.sh >> /var/log/foundryx-backup.log 2>&1' ) | crontab -
crontab -l | tail -n 2
cat > /etc/logrotate.d/foundryx-backup <<'EOF'
/var/log/foundryx-backup.log {
  monthly
  rotate 6
  compress
  create 0600 root root
  missingok
  notifempty
}
EOF
```

### 4. Release, then stop the old container

Release `main` as usual. The release no longer knows the old container, so it leaves it running;
remove it by hand:

```bash
docker rm -f foundryx_ss_pgbackups
docker ps -a --filter name=pgbackups                 # prints no container
```

Before the release this does not last: every older release starts the container again.

### 5. Move the old dumps to Drive, then free the disk

The old folder goes back six months, further than the 30 days on Drive, so it is copied to its own
Drive folder first. Dry run:

```bash
OLD=/opt/foundryx-shared-service/backups
ARCHIVE=gdrive:db-backups/shared-old-local
find "$OLD" -type f -name '*.sql.gz' | sort          # what will go
rclone copy "$OLD" "$ARCHIVE" --include '*.sql.gz' --dry-run
```

Copy and check. "Can't follow symlink" notices for the `latest` links are expected:

```bash
rclone copy "$OLD" "$ARCHIVE" --include '*.sql.gz' && rclone check "$OLD" "$ARCHIVE" --one-way --include '*.sql.gz'; echo "exit=$?"
```

Go on only with `exit=0`, `0 differences found`, and as many matching files as the list above. The
delete below runs the same check again and does nothing when it fails:

```bash
rclone check "$OLD" "$ARCHIVE" --one-way --include '*.sql.gz' \
  && find "$OLD" -type f -name '*.sql.gz' -delete \
  && find "$OLD" -xtype l -delete \
  && find "$OLD" -depth -type d -empty -delete
ls -laR "$OLD"; df -h /                              # "No such file" = all gone; anything listed was not a dump
```

The nightly job never touches `shared-old-local`. Delete it by hand when the old months are no
longer wanted: `rclone purge gdrive:db-backups/shared-old-local`.

### Undo

- Cron: `crontab /root/crontab.bak.<date>`.
- The old container comes back by itself with a release of an older commit (it is in that commit's
  `docker-compose.yml`), and writes to the prod disk again. After such a rollback repeat step 4.

## Every month

- `rclone lsf gdrive:db-backups/shared | sort | tail -n 3`: the newest is from last night.
- `ls /var/backups/foundryx-ss-db`: empty. A file there means the last upload failed; the reason is
  in `/var/log/foundryx-backup.log`.
- Restore test: Sorento CRM's `scripts/ops/restore-test.sh` reads the same file names. Give it an
  env file with `BACKUP_NAME=shared`, `RCLONE_DEST=gdrive:db-backups/shared` and this database's
  tables (its runbook `documentation/runbooks/backups.md`, step 7).

## Known limits

- Dumps on Drive are plain gzip, as for Sorento CRM: whoever can open that Google account can read
  them. `BACKUP_ENCRYPT=age` switches encryption on.
- A dump does not carry the server `.env`. Stored credentials in the database are unreadable
  without `FERNET_KEY` and `OMNICHANNEL_FERNET_KEY` (GitHub secrets).
- Up to a day of data is lost if the database dies just before the nightly run.
