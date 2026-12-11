# UHA backup: restic from the Pi to the NAS

Since 2026-12-11. Nightly backup of the UHA Pi (`uharpi`) to the home NAS (`rpi4nas`, OMV) with restic.

| What | Where |
|---|---|
| Log DB `/var/lib/uhalog/uha_log.db` (consistent, see below) + `db_check.json` | snapshot path as on the Pi |
| Grafana DB (SQLite snapshot) | `/var/tmp/uha-backup/grafana.db` |
| Grafana dashboards, config | `/var/lib/grafana/dashboards`, `/etc/grafana` |
| UhaGatePy (code, config, `loads_state.json`, `uha_vars.yaml`), web pages | `/home/pi/UhaGatePy`, `/home/pi/Web` |
| nginx (sites, mTLS CA + CRL), Let's Encrypt, firewall, SSH hardening, fstab, partition table | `/etc/nginx`, `/etc/letsencrypt`, `/etc/nftables.conf`, `/etc/ssh/sshd_config.d`, `/etc/fstab`, `/home/pi/mmcblk0-parttable-2026-12-11.sfdisk` |
| own systemd units and drop-ins, crontab, unattended-upgrades | see `PATHS` in `pi/uha_backup.py` |

Not backed up: Grafana plugins (reinstall), the old `UHA3..5` folders, `/etc/uha-restic` (the backup's own secrets).

## How it works

- **NAS:** `restic-rest-server` (Debian package, its hardened unit), `:8000`, TLS with an own self-signed certificate,
  login (bcrypt in `/etc/restic-rest-server/users.htpasswd`), **`--append-only`** and `--private-repos`.
  Repository `/srv/dev-disk-by-uuid-ab4b458d-…/restic/uharpi` (outside the OMV shared folders), owner `restic-rest-server`.
  The Pi is reachable from the internet (nginx); append-only means that whoever takes over the Pi can add backups
  but cannot delete or overwrite the old ones.
- **Thinning out** (only possible on the NAS): `uha-restic-prune.timer`, Sunday 05:15, as `restic-rest-server`:
  `forget --keep-daily 7 --keep-weekly 5 --keep-monthly 12 --keep-yearly 10 --prune`, then `check`.
  `journalctl -u uha-restic-prune` on the NAS.
- **Pi:** `uha-backup.timer` 02:30 (before the DB check at 03:40), `uha-backup.service` (Nice 19, idle I/O,
  MemoryMax 450 MB) runs `/usr/local/sbin/uha_backup.py`. `journalctl -u uha-backup`.
- **Consistent log DB without a copy on the disk** (the DB may grow to ~10 GB on a 15 GB partition): the script runs
  `wal_checkpoint(TRUNCATE)` and then holds a read transaction that started on the empty WAL. Such a reader uses SQLite's
  read lock 0, which blocks every checkpoint from writing into the database file, so restic reads an unchanged file.
  The gateway keeps logging into the WAL meanwhile; its checkpoints wait until the backup has finished.
- **Status for the web:** `/var/lib/uhalog/backup_status.json`
  `{"time_utc", "result": "ok"|"error", "message", "snapshot", "repo_mb", "last_ok_utc"}`, shown in the section
  "Databáze" of `uha-status.html` (warning when the last OK backup is older than 2 days).

## Passwords (important)

| Secret | NAS | Pi |
|---|---|---|
| repository password (needed for every restore) | `/etc/uha-restic/uharpi.repo` | `/etc/uha-restic/repo.pass` |
| login of the Pi to rest-server | `/etc/uha-restic/uharpi.http` (+ bcrypt hash in `users.htpasswd`) | `/etc/uha-restic/http.pass` |
| TLS certificate (public) | `/etc/restic-rest-server/tls.crt` | `/etc/uha-restic/nas.crt` |

**Keep the repository password also outside the Pi and the NAS** (password manager): without it the backups cannot be
read. Show it (on the NAS): `sudo cat /etc/uha-restic/uharpi.repo`.

## Setup (done 2026-12-11)

```bash
# NAS (from the PC): packages, certificate, login, repository, server config, prune timer
tar -C UHA/backup -cf - nas | ssh rpi4nas 'mkdir -p /tmp/uha-nas && tar -C /tmp/uha-nas -xf - && cd /tmp/uha-nas/nas && sed -i "s/\r$//" * && sudo bash setup_nas.sh uharpi'
# Pi: restic + the secrets from the NAS (never printed)
ssh uharpi 'sudo apt-get install -y restic && sudo install -d -m 700 /etc/uha-restic'
ssh rpi4nas 'sudo cat /etc/uha-restic/uharpi.repo' | ssh uharpi 'sudo sh -c "umask 077; cat > /etc/uha-restic/repo.pass"'
ssh rpi4nas 'sudo cat /etc/uha-restic/uharpi.http' | ssh uharpi 'sudo sh -c "umask 077; cat > /etc/uha-restic/http.pass"'
ssh rpi4nas 'cat /etc/restic-rest-server/tls.crt' | ssh uharpi 'sudo sh -c "cat > /etc/uha-restic/nas.crt"'
# Pi: script + timer (also after every change of pi/*)
./UHA/backup/install_pi.sh
```

## Restore

Easiest on the NAS (local repository, full access), as the server's user:

```bash
sudo -u restic-rest-server env RESTIC_PASSWORD_FILE=/etc/uha-restic/uharpi.repo RESTIC_CACHE_DIR=/var/cache/uha-restic \
    restic -r /srv/dev-disk-by-uuid-ab4b458d-9bc7-421a-a4fa-ff9b98540997/restic/uharpi snapshots
# one file / folder of the newest snapshot into /tmp/restore (then copy it to the Pi)
sudo -u restic-rest-server env RESTIC_PASSWORD_FILE=... RESTIC_CACHE_DIR=... restic -r ... \
    restore latest --target /tmp/restore --include /var/lib/uhalog/uha_log.db
```

Restoring the log DB on the Pi: stop `uhagatepy` and `grafana-server`, copy the file to `/var/lib/uhalog/uha_log.db`
(`root:grafana`, 0660), delete a leftover `-wal` / `-shm`, start both. Without the NAS: the repository folder is a
normal restic repository; any machine with restic and the repository password can read it.
