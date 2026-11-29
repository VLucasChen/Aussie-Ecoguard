#!/usr/bin/env bash
# Download OpenCV and NumPy wheels built for AWS Lambda (Python 3.12, arm64) into the
# folder the OpenCvLayer points at. Run once before "sam deploy"; needs only pip.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
TARGET="$HERE/.build/opencv-layer/python"

rm -rf "$HERE/.build/opencv-layer"
python3 -m pip install --quiet --target "$TARGET" \
  --platform manylinux2014_aarch64 --implementation cp --python-version 3.12 --only-binary=:all: \
  -r "$HERE/opencv-layer-requirements.txt"
du -sh "$TARGET"
