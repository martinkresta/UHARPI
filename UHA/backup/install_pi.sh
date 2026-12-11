#!/bin/bash
# PC (Git Bash): install the backup script and its timer on the Pi. The secrets in /etc/uha-restic are set up once by
# hand (README "Setup"); this script never touches them.
set -euo pipefail
HOST="${UHA_HOST:-uharpi}"
DIR="$(cd "$(dirname "$0")" && pwd)"
TMP=/tmp/uha-backup-install

tar -C "$DIR/pi" -cf - uha_backup.py uha-backup.service uha-backup.timer \
    | ssh "$HOST" "rm -rf $TMP && mkdir $TMP && tar -C $TMP -xf -"
ssh "$HOST" "bash -s" <<EOF
set -euo pipefail
sed -i 's/\r\$//' $TMP/*
sudo install -m 755 $TMP/uha_backup.py /usr/local/sbin/uha_backup.py
sudo install -m 644 $TMP/uha-backup.service $TMP/uha-backup.timer /lib/systemd/system/
rm -rf $TMP
sudo systemctl daemon-reload
sudo systemctl enable --now uha-backup.timer
systemctl list-timers uha-backup.timer --no-pager --no-legend
EOF
