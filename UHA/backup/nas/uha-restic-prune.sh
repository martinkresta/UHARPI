#!/bin/bash
# NAS: thin out the old snapshots of a client repository and check it. Runs as the rest-server user
# (uha-restic-prune.service), directly on the repository folder: the REST server is append-only, so only here
# snapshots can be removed.
# Keep: 7 daily, 5 weekly, 12 monthly, 10 yearly snapshots.
set -euo pipefail
CLIENT=${1:-uharpi}
REPO=/srv/dev-disk-by-uuid-ab4b458d-9bc7-421a-a4fa-ff9b98540997/restic/$CLIENT
export RESTIC_PASSWORD_FILE=/etc/uha-restic/$CLIENT.repo
export RESTIC_CACHE_DIR=/var/cache/uha-restic

restic -r "$REPO" forget --keep-daily 7 --keep-weekly 5 --keep-monthly 12 --keep-yearly 10 --prune
restic -r "$REPO" check
restic -r "$REPO" stats --mode raw-data | grep -E "Total Size|Snapshots"
