#!/usr/bin/env bash
# Copy the models into the model bucket. Run once, in Google Cloud Shell or on a Mac:
#   services/gcp/detector/upload_model.sh <bucket> [speciesnet|clip|all]
#
#   speciesnet  the classifier and its MegaDetector weights   -> gs://<bucket>/speciesnet/<version>/
#   clip        CLIP, the second opinion and pet descriptions -> gs://<bucket>/clip/clip-vit-base-patch32/
#
# Each model gets a ".upload-complete" marker as its last object, so an interrupted upload is
# never mistaken for a finished one (services/gcp/setup.sh looks for the markers).
# Neither step loads a model, so this machine needs no PyTorch: the files are only downloaded
# and copied. Switching to another model version later only changes MODEL_DIR / CLIP_DIR.
set -euo pipefail

BUCKET="$1"
WHAT="${2:-all}"
HANDLE="${KAGGLE_HANDLE:-google/speciesnet/pyTorch/v4.0.3a/1}"
CLIP_REPO="${CLIP_REPO:-openai/clip-vit-base-patch32}"
# Kaggle writes the version as "v4.0.3a"; the bucket folder (and MODEL_DIR) use "4.0.3a".
VERSION="$(echo "$HANDLE" | cut -d/ -f4)"
VERSION="${VERSION#v}"
CLIP_NAME="$(basename "$CLIP_REPO")"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

case "$WHAT" in speciesnet | clip | all) ;; *) echo "Usage: $0 <bucket> [speciesnet|clip|all]" >&2; exit 2 ;; esac

python3 -m venv "$WORK/venv"
"$WORK/venv/bin/pip" install --quiet kagglehub huggingface_hub

mark_complete() { printf 'ok\n' | gcloud storage cp - "gs://$BUCKET/$1/.upload-complete" >/dev/null; }

upload_speciesnet() {
  # The volume is mounted read-only, so the MegaDetector weights listed in info.json are
  # downloaded now rather than on first use. kagglehub prints its progress on stdout, so the
  # folder is passed back through a file.
  "$WORK/venv/bin/python" -c "import kagglehub, sys; open(sys.argv[2], 'w').write(kagglehub.model_download(sys.argv[1]))" \
    "$HANDLE" "$WORK/model_dir.txt"
  local dir detector_url detector_file
  dir="$(cat "$WORK/model_dir.txt")"
  [[ -f "$dir/info.json" ]] || { echo "SpeciesNet download failed: no info.json in '$dir'" >&2; exit 1; }
  detector_url="$("$WORK/venv/bin/python" -c "import json, sys; print(json.load(open(sys.argv[1]))['detector'])" "$dir/info.json")"
  # SpeciesNet looks for the weights under the URL turned into a file name (":" and "/" become
  # "_", as in speciesnet.utils.ModelInfo) and downloads them there if they are missing, which
  # a read-only volume cannot allow. So the file must carry exactly that name.
  detector_file="$("$WORK/venv/bin/python" -c "import sys; print(sys.argv[1].split('?')[0].replace(':', '_').replace('/', '_'))" "$detector_url")"
  curl -fsSL -o "$dir/$detector_file" "$detector_url"
  gcloud storage cp --recursive "$dir/*" "gs://$BUCKET/speciesnet/$VERSION/"
  mark_complete "speciesnet/$VERSION"
}

upload_clip() {
  # Plain file download of the model repository (config, tokenizer and the weights file);
  # the detector's container loads it with PyTorch.
  "$WORK/venv/bin/python" -c "
import sys
from huggingface_hub import snapshot_download
snapshot_download(sys.argv[1], local_dir=sys.argv[2], allow_patterns=[
    'config.json', 'preprocessor_config.json', 'tokenizer.json', 'tokenizer_config.json',
    'vocab.json', 'merges.txt', 'special_tokens_map.json', 'pytorch_model.bin'])" "$CLIP_REPO" "$WORK/clip"
  local file
  for file in config.json preprocessor_config.json tokenizer.json vocab.json merges.txt pytorch_model.bin; do
    [[ -s "$WORK/clip/$file" ]] || { echo "CLIP download is missing $file" >&2; exit 1; }
  done
  rm -rf "$WORK/clip/.cache"
  gcloud storage cp --recursive "$WORK/clip/*" "gs://$BUCKET/clip/$CLIP_NAME/"
  mark_complete "clip/$CLIP_NAME"
}

if [[ "$WHAT" != clip ]]; then upload_speciesnet; fi
if [[ "$WHAT" != speciesnet ]]; then upload_clip; fi

echo "MODEL_DIR=/models/speciesnet/$VERSION"
echo "CLIP_DIR=/models/clip/$CLIP_NAME"
