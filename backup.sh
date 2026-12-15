#!/bin/sh
# Nightly backup: consistent SQLite copy + photos, kept KEEP_DAYS days.
# Installed by deploy/setup-server.sh as root cron at 03:15:
#   /opt/petfinder/backup.sh >> /var/log/petfinder-backup.log 2>&1
#
# Local copies (backups/, mode 600) are as private as data/ itself.
# Copies OFF the server are always encrypted with age; set in .env:
#   BACKUP_AGE_RECIPIENT=age1...      public key (the private key is NOT kept on the server)
#   BACKUP_RCLONE_REMOTE=remote:path  configured once with `sudo rclone config`
# Restore: age -d -i key.txt petfinder-DATE.db.age > petfinder.db
set -eu
umask 077
cd "$(dirname "$0")"
KEEP_DAYS=14
STAMP=$(date +%Y%m%d)

env_value() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -n 1; }

# A failed backup is reported to the admins in Telegram (TELEGRAM_BOT_TOKEN, ADMIN_TG_CHAT_IDS, ADMIN_LANG in .env):
# the script runs itself once more as "--run" and alerts if that run fails.
if [ "${1:-}" != "--run" ]; then
  if "$0" --run; then exit 0; fi
  TOKEN=$(env_value TELEGRAM_BOT_TOKEN); IDS=$(env_value ADMIN_TG_CHAT_IDS)
  case "$(env_value ADMIN_LANG)" in
    ru) MSG="❗ Ночной бэкап не удался ($STAMP). Журнал: /var/log/petfinder-backup.log" ;;
    en) MSG="❗ The nightly backup failed ($STAMP). Log: /var/log/petfinder-backup.log" ;;
    *)  MSG="❗ Noćna rezervna kopija nije uspela ($STAMP). Dnevnik: /var/log/petfinder-backup.log" ;;
  esac
  if [ -n "$TOKEN" ] && [ -n "$IDS" ]; then
    for ID in $(echo "$IDS" | tr ',' ' '); do
      curl -s -o /dev/null --max-time 20 "https://api.telegram.org/bot$TOKEN/sendMessage" \
        --data-urlencode "chat_id=$ID" --data-urlencode "text=$MSG" || true
    done
  fi
  echo "backup $STAMP FAILED" >&2
  exit 1
fi
RECIPIENT=$(env_value BACKUP_AGE_RECIPIENT)
REMOTE=$(env_value BACKUP_RCLONE_REMOTE)

if [ ! -f data/petfinder.db ]; then echo "no database yet, nothing to back up"; exit 0; fi
mkdir -p backups
chmod 700 backups
sqlite3 data/petfinder.db ".backup backups/petfinder-$STAMP.db"
tar -czf "backups/photos-$STAMP.tar.gz" -C data photos
find backups -type f -exec chmod 600 {} +

# Copies older than KEEP_DAYS go, so a deleted report is gone from backups within KEEP_DAYS
find backups -type f -mtime +$((KEEP_DAYS - 1)) -delete

if [ -n "$REMOTE" ]; then
  if [ -z "$RECIPIENT" ]; then
    echo "BACKUP_RCLONE_REMOTE is set but BACKUP_AGE_RECIPIENT is not: refusing to copy unencrypted data off the server" >&2
    exit 1
  fi
  OUT=backups/offsite
  rm -rf "$OUT"; mkdir -p "$OUT"
  age -r "$RECIPIENT" -o "$OUT/petfinder-$STAMP.db.age" "backups/petfinder-$STAMP.db"
  age -r "$RECIPIENT" -o "$OUT/photos-$STAMP.tar.gz.age" "backups/photos-$STAMP.tar.gz"
  rclone copy "$OUT" "$REMOTE"
  rclone delete --min-age "${KEEP_DAYS}d" "$REMOTE"
  rm -rf "$OUT"
  echo "backup $STAMP done, encrypted copy sent to $REMOTE"
else
  echo "backup $STAMP done (local only: set BACKUP_RCLONE_REMOTE and BACKUP_AGE_RECIPIENT for an off-server copy)"
fi
