#!/usr/bin/env bash
# One-shot Google Cloud setup, run from the repository root in Google Cloud Shell.
#
#   USER_POOL_ID=... WEB_CLIENT_ID=... API_URL=... services/gcp/setup.sh
#       deploys the search service (query by file, lost-pet photo search, /whoami);
#   USER_POOL_ID=... WEB_CLIENT_ID=... API_URL=... MACHINE_CLIENT_ID=... MEDIA_BUCKET=... services/gcp/setup.sh --detector
#       first creates the model bucket, uploads the models and deploys the detector.
#
# The values are the AWS stack outputs (UserPoolId, UserPoolClientId, ApiUrl, MachineClientId,
# MediaBucketName); none of them is secret. Without API_URL the search service still starts,
# but its search routes answer 503. ALLOWED_ORIGIN defaults to the local web dev server.
set -euo pipefail

PROJECT="${GCP_PROJECT:?set GCP_PROJECT to your Google Cloud project ID}"
REGION=australia-southeast1
COGNITO_REGION=ap-southeast-2
SPECIESNET_VERSION=4.0.3a                # folder names in the model bucket, which MODEL_DIR and CLIP_DIR point at
CLIP_NAME=clip-vit-base-patch32
ALLOWED_ORIGIN="${ALLOWED_ORIGIN:-https://fit-3184-aussie-eco-guard.vercel.app}"
: "${USER_POOL_ID:?set USER_POOL_ID (AWS output UserPoolId)}"
: "${WEB_CLIENT_ID:?set WEB_CLIENT_ID (AWS output UserPoolClientId)}"
HERE="$(cd "$(dirname "$0")" && pwd)"

gcloud config set project "$PROJECT" >/dev/null
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com storage.googleapis.com

# Source deploys build with the default compute service account; newer projects must give it
# the Cloud Run Builder role first.
NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
COMPUTE_SA="$NUMBER-compute@developer.gserviceaccount.com"
gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$COMPUTE_SA" \
  --role=roles/run.builder --condition=None >/dev/null

url_of() { gcloud run services describe "ecoguard-$1" --region "$REGION" --format='value(status.url)'; }

# The services check Cognito tokens themselves, so Cloud Run's own IAM check is switched off.
# If an organisation policy forbids public (allUsers) services, the deploy still succeeds but
# Google answers 403; --no-invoker-iam-check then has the same effect without allUsers.
# A role granted a moment ago can take a minute or two to apply, so a failed build is retried once.
deploy() {
  local service="$1"; shift
  if ! "$HERE/deploy.sh" "$service" --quiet --allow-unauthenticated "$@"; then
    echo "Deploy of $service failed; waiting 90 s for IAM changes to apply, then retrying once."
    sleep 90
    "$HERE/deploy.sh" "$service" --quiet --allow-unauthenticated "$@"
  fi
  if [[ "$(curl -s -o /dev/null -w '%{http_code}' "$(url_of "$service")/health")" == "403" ]]; then
    gcloud run services update "ecoguard-$service" --region "$REGION" --no-invoker-iam-check --quiet
  fi
}

COGNITO_ENV="COGNITO_REGION=$COGNITO_REGION,COGNITO_USER_POOL_ID=$USER_POOL_ID,COGNITO_WEB_CLIENT_ID=$WEB_CLIENT_ID,ALLOWED_ORIGIN=$ALLOWED_ORIGIN"

# ------------------------------------------------------------------ detector (optional)
if [[ "${1:-}" == "--detector" ]]; then
  : "${MACHINE_CLIENT_ID:?set MACHINE_CLIENT_ID (AWS output MachineClientId)}"
  : "${MEDIA_BUCKET:?set MEDIA_BUCKET (AWS output MediaBucketName)}"
  MODEL_BUCKET="$PROJECT-models"
  gcloud storage buckets describe "gs://$MODEL_BUCKET" >/dev/null 2>&1 ||
    gcloud storage buckets create "gs://$MODEL_BUCKET" --location="$REGION" --uniform-bucket-level-access
  # upload_model.sh writes ".upload-complete" last, so a model that was only half uploaded is uploaded again.
  uploaded() { gcloud storage ls "gs://$MODEL_BUCKET/$1/.upload-complete" >/dev/null 2>&1; }
  if ! uploaded "speciesnet/$SPECIESNET_VERSION"; then
    KAGGLE_HANDLE="google/speciesnet/pyTorch/v$SPECIESNET_VERSION/1" "$HERE/detector/upload_model.sh" "$MODEL_BUCKET" speciesnet
  fi
  if ! uploaded "clip/$CLIP_NAME"; then
    "$HERE/detector/upload_model.sh" "$MODEL_BUCKET" clip
  fi
  gcloud storage buckets add-iam-policy-binding "gs://$MODEL_BUCKET" \
    --member="serviceAccount:$COMPUTE_SA" --role=roles/storage.objectViewer >/dev/null

  # The container loads the models as it starts and /ready answers 200 only once they are in memory;
  # the startup probe holds traffic back until then (60 x 10 s, Cloud Run's 600 s maximum), and
  # startup CPU boost gives it more CPU while it loads. MIN_INSTANCES=1 keeps one instance warm.
  deploy detector --execution-environment gen2 --memory 4Gi --cpu 2 --concurrency 4 --timeout 900 --max-instances 2 \
    --cpu-boost --startup-probe=httpGet.path=/ready,periodSeconds=10,timeoutSeconds=5,failureThreshold=60 \
    ${MIN_INSTANCES:+--min-instances "$MIN_INSTANCES"} \
    --add-volume "name=models,type=cloud-storage,bucket=$MODEL_BUCKET,readonly=true" \
    --add-volume-mount volume=models,mount-path=/models \
    --set-env-vars "$COGNITO_ENV,COGNITO_MACHINE_CLIENT_ID=$MACHINE_CLIENT_ID,MEDIA_BUCKET_HOST=$MEDIA_BUCKET.s3.$COGNITO_REGION.amazonaws.com,MODEL_DIR=/models/speciesnet/$SPECIESNET_VERSION,CLIP_DIR=/models/clip/$CLIP_NAME"
fi
DETECTOR_URL="$(url_of detector 2>/dev/null || true)"

# ------------------------------------------------------------------ search
[[ -n "${API_URL:-}" ]] || echo "Warning: API_URL is not set, so the search routes will answer 503 until it is."
[[ -n "$DETECTOR_URL" ]] || echo "Warning: the detector is not deployed yet (run with --detector), so search answers 503."
deploy search --memory 1Gi --timeout 600 --max-instances 2 \
  --set-env-vars "$COGNITO_ENV,AWS_API_URL=${API_URL:-},DETECTOR_URL=$DETECTOR_URL"
SEARCH_URL="$(url_of search)"

echo
if [[ -n "$DETECTOR_URL" ]]; then
  echo "detector: $DETECTOR_URL"
  echo "  /health          -> $(curl -s "$DETECTOR_URL/health")"
  echo "  /ready           -> $(curl -s "$DETECTOR_URL/ready")"
  if [[ "$(curl -s -o /dev/null -w '%{http_code}' "$DETECTOR_URL/health")" != "200" ]]; then
    echo "WARNING: the detector reports missing model files (see above); it cannot recognise anything yet." >&2
  fi
fi
echo "search:   $SEARCH_URL"
echo "  /health          -> $(curl -s "$SEARCH_URL/health")"
echo "  /whoami no token -> HTTP $(curl -s -o /dev/null -w '%{http_code}' "$SEARCH_URL/whoami") (expected 401)"
if [[ -n "$DETECTOR_URL" ]]; then
  echo "Next, in AWS (infra/aws): sam deploy --parameter-overrides DetectorUrl=$DETECTOR_URL"
fi
