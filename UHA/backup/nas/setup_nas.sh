#!/bin/bash
# NAS (rpi4nas, Debian + OMV): restic REST server for the backups of the UHA Pi. Run as root; safe to run again
# (keeps existing passwords, certificate and repository).
#   - packages restic + restic-rest-server (Debian), service restic-rest-server.service (the package's hardened unit)
#   - data:   /srv/<disk>/restic/<user>/   (outside the OMV shared folders, so OMV never changes its permissions)
#   - server: :8000, TLS (own self-signed certificate), basic auth, --append-only (a client can add backups but not
#             delete or overwrite them), --private-repos (each user only its own repo /<user>/)
#   - secrets in /etc/uha-restic (never printed): <user>.http = the client's login password,
#             <user>.repo = the repository password (also needed to restore - keep a copy outside the NAS!)
#   - forget / prune / check: uha-restic-prune.timer, locally on the NAS as the server's user (README)
set -euo pipefail

DISK=/srv/dev-disk-by-uuid-ab4b458d-9bc7-421a-a4fa-ff9b98540997
DATA=$DISK/restic
CONF=/etc/restic-rest-server
SECRETS=/etc/uha-restic
SRV_USER=restic-rest-server
CLIENT=${1:-uharpi}
HERE="$(cd "$(dirname "$0")" && pwd)"

[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
DEBIAN_FRONTEND=noninteractive apt-get install -y -q restic restic-rest-server python3-bcrypt >/dev/null

install -d -o "$SRV_USER" -g "$SRV_USER" -m 0750 "$DATA"
install -d -o root -g "$SRV_USER" -m 0750 "$SECRETS"
install -d -o "$SRV_USER" -g "$SRV_USER" -m 0700 /var/cache/uha-restic

# TLS certificate (10 years); the client pins it with --cacert
if [ ! -f "$CONF/tls.crt" ]; then
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 -subj "/CN=rpi4nas.lan" \
        -addext "subjectAltName=DNS:rpi4nas.lan,DNS:rpi4nas,IP:192.168.1.176" \
        -keyout "$CONF/tls.key" -out "$CONF/tls.crt" 2>/dev/null
    chown root:"$SRV_USER" "$CONF/tls.key"
    chmod 640 "$CONF/tls.key"
    echo "TLS certificate created"
fi

newpass() { (umask 077; openssl rand -base64 36 | tr -d '/+=\n' | cut -c1-40 > "$1"); }

# login of the client (bcrypt line in the htpasswd file, replaces an older line of the same user)
[ -f "$SECRETS/$CLIENT.http" ] || newpass "$SECRETS/$CLIENT.http"
python3 - "$CONF/users.htpasswd" "$CLIENT" "$SECRETS/$CLIENT.http" <<'EOF'
import sys, bcrypt
path, user, secret = sys.argv[1:]
password = open(secret).read().strip().encode()
lines = [l for l in open(path).read().splitlines() if not l.startswith(user + ":")]
lines.append(user + ":" + bcrypt.hashpw(password, bcrypt.gensalt(rounds=10)).decode())
open(path, "w").write("\n".join(lines) + "\n")
EOF
chown root:"$SRV_USER" "$CONF/users.htpasswd"
chmod 640 "$CONF/users.htpasswd"

# repository (format 2, compressed), created locally as the server's user
if [ ! -f "$SECRETS/$CLIENT.repo" ]; then
    newpass "$SECRETS/$CLIENT.repo"
fi
chown root:"$SRV_USER" "$SECRETS/$CLIENT.repo"
chmod 640 "$SECRETS/$CLIENT.repo"
if [ ! -f "$DATA/$CLIENT/config" ]; then
    sudo -u "$SRV_USER" restic init --repo "$DATA/$CLIENT" --password-file "$SECRETS/$CLIENT.repo" \
        --cache-dir /var/cache/uha-restic
fi

cat > /etc/default/restic-rest-server <<EOF
# written by UHARPI UHA/backup/nas/setup_nas.sh
LISTEN = :8000
BACKUP_DIR = $DATA
ARGS = "--htpasswd-file $CONF/users.htpasswd --append-only --private-repos --tls --tls-cert $CONF/tls.crt --tls-key $CONF/tls.key"
EOF

# weekly forget / prune / check (full access, locally - the server itself is append-only)
install -m 755 "$HERE/uha-restic-prune.sh" /usr/local/sbin/uha-restic-prune.sh
install -m 644 "$HERE/uha-restic-prune.service" "$HERE/uha-restic-prune.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now uha-restic-prune.timer >/dev/null
systemctl enable restic-rest-server >/dev/null 2>&1
systemctl restart restic-rest-server
sleep 1
systemctl is-active restic-rest-server
