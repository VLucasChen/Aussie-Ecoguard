"""Cloud Run detector service.

POST /detect         machine token from AWS (tagger):
                     {"images": [{"id": "...", "url": "<presigned S3 GET URL>"}]}
GET  /ready          200 once the models are loaded (the Cloud Run startup probe), 503 before
GET  /health         checks the model files are on the volume
POST /detect-upload  user ID token (forwarded by the search service), multipart "file"
                     (repeat it for video frames, up to 16); the files only ever sit in the
                     container's in-memory /tmp and are deleted straight after detection.

Both return {"results": [{"id", "tags": {"fox": 2}, "animals": [...], "model"}]}.
"""
import logging
import os
import tempfile
import threading
import urllib.parse
import urllib.request
from functools import wraps

import model
from cognito_auth import AuthError, CognitoVerifier, bearer_token
from flask import Flask, g, jsonify, request

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024
verifier = None
logger = logging.getLogger("detector")
warm = {"state": "not started"}     # not started -> loading -> ready | failed
MAX_IMAGES = 16
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
SCOPE = "ecoguard-ml/detect"


def get_verifier():
    global verifier
    if verifier is None:
        verifier = CognitoVerifier(os.environ.get("COGNITO_REGION", "ap-southeast-2"),
                                   os.environ["COGNITO_USER_POOL_ID"])
    return verifier


def authorised(kind):
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            try:
                token = bearer_token(request.headers.get("Authorization"))
                if kind == "machine":
                    g.claims = get_verifier().verify_machine(token, os.environ["COGNITO_MACHINE_CLIENT_ID"], SCOPE)
                else:
                    g.claims = get_verifier().verify_user(token, os.environ["COGNITO_WEB_CLIENT_ID"])
            except AuthError as err:
                return jsonify({"message": err.message}), err.status
            return view(*args, **kwargs)
        return wrapper
    return decorator


def allowed_url(url):
    """Only HTTPS URLs on our own media bucket, so the service cannot be used to fetch anything else."""
    parsed = urllib.parse.urlparse(str(url))
    return parsed.scheme == "https" and parsed.netloc.lower() == os.environ["MEDIA_BUCKET_HOST"].lower()


def download(url, path):
    with urllib.request.urlopen(url, timeout=30) as response, open(path, "wb") as out:
        size = 0
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_DOWNLOAD_BYTES:
                raise ValueError("Image too large.")
            out.write(chunk)


def start_warm_up():
    """Load the models in the background as the container starts (see gunicorn.conf.py).

    Cloud Run's startup probe calls /ready, so no request reaches this instance until the models
    are in memory: a redeployed or newly added instance never makes a request wait for loading.
    """
    def run():
        warm["state"] = "loading"
        try:
            warm.update(model.warm_up(), state="ready")
            logger.warning("Models ready: %s", warm)
        except Exception:   # noqa: BLE001 - reported by /ready; the probe then restarts the instance
            logger.exception("Loading the models failed")
            warm["state"] = "failed"
    threading.Thread(target=run, name="warm-up", daemon=True).start()


@app.get("/ready")
def ready():
    if warm["state"] == "ready":
        return jsonify(warm)
    return jsonify({"status": warm["state"]}), 500 if warm["state"] == "failed" else 503


@app.get("/health")
def health():
    missing = model.missing_model_files()
    if missing:
        return jsonify({"status": "model files missing", "missing": missing}), 503
    return jsonify({"status": "ok", "modelDir": os.environ.get("MODEL_DIR")})


@app.post("/detect")
@authorised("machine")
def detect():
    images = (request.get_json(silent=True) or {}).get("images")
    if not isinstance(images, list) or not 1 <= len(images) <= MAX_IMAGES:
        return jsonify({"message": f'"images" must be a list of 1 to {MAX_IMAGES} items.'}), 400
    rejected = [i for i in images if not (isinstance(i, dict) and i.get("id") and allowed_url(i.get("url")))]
    if rejected:
        # Only the host is echoed (never the signed query string), so a mismatch is easy to spot in the caller's log.
        host = urllib.parse.urlparse(str(rejected[0].get("url") if isinstance(rejected[0], dict) else "")).netloc
        return jsonify({"message": "Every image needs an id and an https URL on the media bucket.",
                        "rejectedHost": host}), 400

    config = model.load_config()
    with tempfile.TemporaryDirectory() as folder:
        paths, failed = [], {}
        for n, image in enumerate(images):
            path = os.path.join(folder, f"{n}.img")
            try:
                download(image["url"], path)
                paths.append((image["id"], path))
            except Exception:   # noqa: BLE001 - report per image, keep the batch going
                failed[image["id"]] = "Could not download the image."
        detected = model.detect([p for _, p in paths], config) if paths else []
    results = [{"id": image_id, **result} for (image_id, _), result in zip(paths, detected, strict=True)]
    results += [{"id": image_id, "tags": {}, "animals": [], "error": error} for image_id, error in failed.items()]
    return jsonify({"results": results})


@app.post("/detect-upload")
@authorised("user")
def detect_upload():
    uploads = [u for u in request.files.getlist("file") if u.filename]
    if not 1 <= len(uploads) <= MAX_IMAGES:
        return jsonify({"message": f'Send 1 to {MAX_IMAGES} images as multipart form field "file".'}), 400
    config = model.load_config()
    with tempfile.TemporaryDirectory() as folder:   # Cloud Run's /tmp is in memory
        paths = []
        for n, upload in enumerate(uploads):
            paths.append(os.path.join(folder, f"{n}.img"))
            upload.save(paths[-1])
        detected = model.detect(paths, config)
    return jsonify({"results": [{"id": u.filename, **r} for u, r in zip(uploads, detected, strict=True)]})
