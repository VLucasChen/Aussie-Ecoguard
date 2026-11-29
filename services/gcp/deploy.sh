#!/usr/bin/env bash
# Deploy a Google Cloud service to Cloud Run.
# Usage: services/gcp/deploy.sh <service> [extra "gcloud run deploy" flags]
# The service folder and the shared modules in common/ are staged together, so every
# service image gets the same Cognito token verification code.
set -euo pipefail

SERVICE="$1"; shift
HERE="$(cd "$(dirname "$0")" && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

cp -R "$HERE/$SERVICE/." "$STAGE/"
cp "$HERE/common/"*.py "$STAGE/"

gcloud run deploy "ecoguard-$SERVICE" --source "$STAGE" --region australia-southeast1 "$@"
