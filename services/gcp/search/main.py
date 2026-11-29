"""Cloud Run search service: query by uploaded file and lost-pet search by photo (spec 4.3).

GET  /whoami           the verified Cognito user (cross-cloud token check)
POST /search/by-file   multipart "file" (image or video): detect the species in it, then
                       return every stored file that contains that set of species
POST /search/lost-pet  multipart "file" (photo of the missing pet), optional "days":
                       recent public sightings of similar-looking pets

Every route except /health requires the user's Cognito ID token, verified here with
Cognito's public keys. The same token is passed on to the detector (Cloud Run) and to
the AWS API, so each service checks the user itself and no service holds another's
credentials. The query file is never stored: it stays in memory (Cloud Run's /tmp is
in memory too) for the length of the request.
"""
import math
import os
import tempfile
from functools import wraps

import requests
from flask import Flask, g, jsonify, request

from cognito_auth import AuthError, CognitoVerifier, bearer_token

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 30 * 1024 * 1024    # Cloud Run accepts up to 32 MiB
verifier = None

IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "bmp"}
VIDEO_EXTENSIONS = {"mp4", "mov", "avi"}
FRAME_INTERVAL_SECONDS = 10
MAX_FRAMES = 16                                        # one detector request
TIMEOUT_SECONDS = 300                                  # the detector's first request loads the models


def get_verifier():
    global verifier
    if verifier is None:
        verifier = CognitoVerifier(os.environ.get("COGNITO_REGION", "ap-southeast-2"),
                                   os.environ["COGNITO_USER_POOL_ID"])
    return verifier


def require_user(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            g.token = bearer_token(request.headers.get("Authorization"))
            g.claims = get_verifier().verify_user(g.token, os.environ["COGNITO_WEB_CLIENT_ID"])
        except AuthError as err:
            return jsonify({"message": err.message}), err.status
        return view(*args, **kwargs)
    return wrapper


@app.after_request
def add_cors_headers(response):
    # No permissive wildcard default: explicitly configure the trusted web origin.
    # Browser CORS is not an authentication mechanism; require_user still validates JWTs.
    allowed_origin = os.environ.get("ALLOWED_ORIGIN", "").rstrip("/")
    request_origin = request.headers.get("Origin", "")
    if allowed_origin and request_origin == allowed_origin:
        response.headers["Access-Control-Allow-Origin"] = allowed_origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return response


class RequestFailed(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


@app.errorhandler(RequestFailed)
def request_failed(err):
    return jsonify({"message": err.message}), err.status


@app.errorhandler(413)
def too_large(_):
    return jsonify({"message": "The file is too large (30 MB at most)."}), 413


# ------------------------------------------------------------------ media
def kind_of(upload):
    extension = upload.filename.rsplit(".", 1)[-1].lower() if "." in upload.filename else ""
    mimetype = (upload.mimetype or "").lower()
    if extension in VIDEO_EXTENSIONS or mimetype.startswith("video/"):
        return "video"
    if extension in IMAGE_EXTENSIONS or mimetype.startswith("image/"):
        return "image"
    return None


def video_frames(data):
    """One JPEG frame per 10 seconds (as the upload pipeline does), at most MAX_FRAMES."""
    import cv2
    with tempfile.NamedTemporaryFile(suffix=".video") as video:
        video.write(data)
        video.flush()
        capture = cv2.VideoCapture(video.name)
        try:
            fps = capture.get(cv2.CAP_PROP_FPS)
            if not capture.isOpened() or not fps or math.isnan(fps) or fps <= 0:
                raise RequestFailed(400, "The video could not be read.")
            step, index, frames = max(1, round(fps * FRAME_INTERVAL_SECONDS)), 0, []
            while len(frames) < MAX_FRAMES and capture.grab():
                if index % step == 0:
                    ok, frame = capture.retrieve()
                    if ok:
                        frames.append(cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes())
                index += 1
        finally:
            capture.release()
    if not frames:
        raise RequestFailed(400, "The video has no readable frames.")
    return frames


def uploaded_images(allow_video):
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise RequestFailed(400, 'Send the file as multipart form field "file".')
    kind = kind_of(upload)
    if kind is None or (kind == "video" and not allow_video):
        accepted = "a JPEG, PNG or WebP image" + (" or an MP4, MOV or AVI video" if allow_video else "")
        raise RequestFailed(415, f"Send {accepted}.")
    data = upload.read()
    return kind, (video_frames(data) if kind == "video" else [data])


# ------------------------------------------------------------------ other services
def service_url(name):
    url = os.environ.get(name, "").rstrip("/")
    if not url:
        raise RequestFailed(503, f"{name} is not configured.")
    return url


def detect(images):
    """Detector results for in-memory images, using the caller's own ID token."""
    files = [("file", (f"{n:04d}.jpg", data, "image/jpeg")) for n, data in enumerate(images)]
    try:
        response = requests.post(f"{service_url('DETECTOR_URL')}/detect-upload", files=files,
                                 headers={"Authorization": f"Bearer {g.token}"}, timeout=TIMEOUT_SECONDS)
    except requests.RequestException as err:
        raise RequestFailed(502, "The detector could not be reached.") from err
    if response.status_code != 200:
        raise RequestFailed(502, f"The detector answered {response.status_code}.")
    return response.json()["results"]


def aws_api(path, body):
    """Call the AWS REST API as the user (its Cognito authorizer takes the raw ID token)."""
    try:
        response = requests.post(f"{service_url('AWS_API_URL')}{path}", json=body,
                                 headers={"Authorization": g.token}, timeout=30)
    except requests.RequestException as err:
        raise RequestFailed(502, "The AWS API could not be reached.") from err
    if response.status_code != 200:
        try:
            message = response.json().get("message")
        except ValueError:
            message = None
        raise RequestFailed(502 if response.status_code >= 500 else response.status_code,
                            message or f"The AWS API answered {response.status_code}.")
    return response.json()


def combine(results):
    """Species -> count, the most seen in any one image or frame (as the tagger counts)."""
    tags = {}
    for result in results:
        for species, count in (result.get("tags") or {}).items():
            tags[species] = max(tags.get(species, 0), int(count))
    return tags


# ------------------------------------------------------------------ routes
@app.get("/health")
def health():
    return jsonify({"status": "ok"})


@app.get("/whoami")
@require_user
def whoami():
    claims = g.claims
    return jsonify({"cloud": "gcp", "sub": claims.get("sub"), "email": claims.get("email"),
                    "firstName": claims.get("given_name"), "lastName": claims.get("family_name")})


@app.post("/search/by-file")
@require_user
def search_by_file():
    kind, images = uploaded_images(allow_video=True)
    tags = combine(detect(images))
    if not tags:
        return jsonify({"fileType": kind, "framesChecked": len(images), "detectedTags": {}, "count": 0,
                        "files": [], "message": "No animals were recognised in the file."})
    # Files that contain the same set of species (each at least once).
    found = aws_api("/query/tags", sorted(tags))
    return jsonify({"fileType": kind, "framesChecked": len(images), "detectedTags": tags,
                    "query": found["query"], "count": found["count"], "files": found["files"]})


@app.post("/search/lost-pet")
@require_user
def search_lost_pet():
    try:
        days = int(request.form.get("days", 30))
    except ValueError:
        raise RequestFailed(400, '"days" must be a whole number.') from None
    species = (request.form.get("species") or "").strip().lower() or None
    _, images = uploaded_images(allow_video=False)
    [result] = detect(images)
    pets = [a for a in result.get("animals", []) if a.get("embedding") and (species is None or a["species"] == species)]
    if not pets:
        return jsonify({"message": "No cat or dog was recognised in the photo."}), 422
    pet = max(pets, key=lambda a: a.get("detectionScore", a.get("score", 0)))
    description = {k: pet.get(k) for k in ("species", "colours", "breeds", "embedding")}
    found = aws_api("/query/lost-pet", {"pet": description, "days": days})
    return jsonify({"pet": {k: pet.get(k) for k in ("species", "colour", "breed", "bbox")},
                    "days": days, "count": found["count"], "matches": found["matches"]})
