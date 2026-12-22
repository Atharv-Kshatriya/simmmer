#!/usr/bin/env bash
# Writes .env.render: the settings to paste into Render, with new secrets. Run once from Git Bash:
#
#   bash deploy/render-env.sh
#
# Then put the Supabase connection string in it yourself. The file is git-ignored; never commit it.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -e .env.render ]; then
  echo ".env.render already exists; not overwriting it (its CONTACT_KEY unlocks stored phone numbers)."
  exit 1
fi
umask 077
cat > .env.render <<END
SIMMMER_DATABASE_URL=PASTE_SUPABASE_SESSION_POOLER_URL?sslmode=require
SIMMMER_SINGLE_PROCESS=1
SIMMMER_QC_LOOKBACK_HOURS=6
PORT=8000
SIMMMER_TZ=Asia/Kolkata
SIMMMER_ICON_MODEL=icon_global
SIMMMER_CORRECTOR=none
SIMMMER_CHANNEL=assisted
SIMMMER_ADMIN_TOKEN=$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=')
SIMMMER_CONTACT_KEY=$(openssl rand -base64 32 | tr '+/' '-_')
END
echo "Wrote .env.render. Next: replace PASTE_SUPABASE_SESSION_POOLER_URL in it."
