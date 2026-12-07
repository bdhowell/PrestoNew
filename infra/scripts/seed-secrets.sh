#!/usr/bin/env bash
# Add values to the hand-managed Secret Manager secrets created by infra/bootstrap.
# Values go straight to Secret Manager and never touch Terraform state or disk.
#
# Secrets that already have a version are skipped unless --rotate NAME is given.
# Rotated values take effect on the next Cloud Run revision (next deploy).
#
# Usage: infra/scripts/seed-secrets.sh [--project ID] [--rotate SECRET_ID]
set -euo pipefail

project="presto-516720"
rotate=""
while [ $# -gt 0 ]; do
  case "$1" in
    --project) project="$2"; shift 2 ;;
    --rotate) rotate="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

has_version() {
  [ -n "$(gcloud secrets versions list "$1" --project "$project" \
    --filter='state=ENABLED' --limit=1 --format='value(name)')" ]
}

add_version() {
  # Reads the value from stdin; no trailing newline is stored.
  gcloud secrets versions add "$1" --project "$project" --data-file=- >/dev/null
  echo "  $1: version added"
}

prompt() {
  local value
  read -r -s -p "  $2: " value
  echo >&2
  [ -n "$value" ] || { echo "  empty value; aborting" >&2; exit 1; }
  printf '%s' "$value"
}

seed() {
  local id="$1" kind="$2" label="$3"
  if has_version "$id" && [ "$rotate" != "$id" ]; then
    echo "  $id: already set (use --rotate $id to replace)"
    return
  fi
  case "$kind" in
    random) openssl rand -base64 48 | tr -d '\n' | add_version "$id" ;;
    fernet) openssl rand 32 | openssl base64 -A | tr '+/' '-_' | add_version "$id" ;;
    prompt) prompt "$id" "$label" | add_version "$id" ;;
  esac
}

echo "Seeding secrets in $project"
seed secret-key              random "session and account-link signing key"
seed sharing-encryption-key  fernet "Fernet key for sharing invitations"
seed openai-api-key          prompt "OpenAI API key"
seed docling-service-api-key prompt "Docling service API key"
echo "Done."
