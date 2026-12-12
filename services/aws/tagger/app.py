"""Tag uploads with species by calling the Google Cloud detector.

Triggers:
* EventBridge "Object Created" for images/<sha256>.<ext>  -> detect on the image;
* asynchronous invoke from video_frames {"sha256", "frameKeys"} -> detect on every frame.

The detector gets presigned GET URLs (it never holds AWS credentials) and a Cognito
machine-to-machine token. A video's count for a species is the most seen in any single
frame, so one fox crossing three frames is one fox. Tags, status READY and the recent-
files index are written in one transaction with the tag index.
"""
import json
import logging
import os
import urllib.error
import urllib.request
from decimal import Decimal

import boto3
from botocore.config import Config
from eco_common import m2m
from eco_common.files import MEDIA_PATH_RE, ConcurrentUpdate, file_key, reject_media, table, write_tags

logger = logging.getLogger()
logger.setLevel(logging.INFO)

REGION = os.environ.get("AWS_REGION", "ap-southeast-2")
# The detector only downloads from <bucket>.s3.<region>.amazonaws.com. Left to itself, boto3 signs
# links for <bucket>.s3.amazonaws.com, which the detector refuses (HTTP 400), so the regional
# endpoint and virtual-host addressing are set explicitly.
s3 = boto3.client("s3", region_name=REGION, endpoint_url=f"https://s3.{REGION}.amazonaws.com",
                  config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
# One detector request must finish within Cloud Run's request timeout (900 s), model loading on a
# cold instance included. Measured on 2 CPU cores: about 7 s per image, 110 s to load the models.
BATCH_SIZE = int(os.environ.get("DETECTOR_BATCH_SIZE", "4"))
URL_SECONDS = 900
MAX_ATTEMPTS = 3


def presigned(key):
    return s3.generate_presigned_url("get_object", Params={"Bucket": os.environ["MEDIA_BUCKET"], "Key": key},
                                     ExpiresIn=URL_SECONDS)


def delete_rejected(key, sha256):
    """Delete a rejected image and any thumbnail already made for it."""
    s3.delete_objects(Bucket=os.environ["MEDIA_BUCKET"],
                      Delete={"Objects": [{"Key": key}, {"Key": f"thumbnails/{sha256}.jpg"}], "Quiet": True})


def call_detector(keys):
    """Detection results for the given S3 keys, in order."""
    results = {}
    for start in range(0, len(keys), BATCH_SIZE):
        batch = keys[start:start + BATCH_SIZE]
        body = json.dumps({"images": [{"id": k, "url": presigned(k)} for k in batch]}).encode()
        request = urllib.request.Request(
            f"{os.environ['DETECTOR_URL'].rstrip('/')}/detect", data=body, method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {m2m.get_access_token()}"})
        try:
            with urllib.request.urlopen(request, timeout=float(os.environ.get("DETECTOR_TIMEOUT", "840"))) as response:
                for result in json.load(response)["results"]:
                    results[result["id"]] = result
        except urllib.error.HTTPError as err:
            # The detector says why it refused (e.g. which host it rejected); urllib alone only says "400".
            logger.error("Detector answered HTTP %s: %s", err.code, err.read(500).decode(errors="replace"))
            raise
    return [results.get(k, {"tags": {}, "animals": [], "error": "No result."}) for k in keys]


def combine(results):
    """Species -> count: the largest count seen in any one image or frame."""
    tags = {}
    for result in results:
        for species, count in (result.get("tags") or {}).items():
            tags[species] = max(tags.get(species, 0), int(count))
    return tags


def to_dynamo(value):
    """JSON numbers -> Decimal, as DynamoDB requires."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: to_dynamo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_dynamo(v) for v in value]
    return value


UNREADABLE = "The image could not be processed."   # what the detector says about a corrupted image
ANIMAL_FIELDS = ("species", "score", "bbox", "colour", "colours", "breed", "breeds", "embedding")


def animals_for_record(results):
    """What the lost-pet search needs later: species, box and, for pets, colour, breed and
    embedding, per animal (images only)."""
    if len(results) != 1:
        return None
    return [to_dynamo({k: a[k] for k in ANIMAL_FIELDS if a.get(k) is not None})
            for a in results[0].get("animals", [])]


def save(sha256, results):
    tags = combine(results)
    models = sorted({r.get("model") for r in results if r.get("model")})
    for _ in range(MAX_ATTEMPTS):
        item = table().get_item(Key=file_key(sha256), ConsistentRead=True).get("Item")
        if not item:
            logger.warning("No file record for %s; nothing to tag", sha256)
            return None
        if item.get("status") == "INVALID":
            logger.warning("%s was rejected as unreadable; nothing to tag", sha256)
            return None
        fields = {"status": "READY", "GSI1PK": "FILE", "GSI1SK": item.get("createdAt", ""),
                  "modelVersion": ",".join(models) or "unknown",
                  "detectionErrors": sum(1 for r in results if r.get("error"))}
        animals = animals_for_record(results)
        if animals is not None:
            fields["animals"] = animals
        try:
            return write_tags(item, tags, set_fields=fields, remove_fields=["expiresAt"])
        except ConcurrentUpdate:
            continue
    raise RuntimeError(f"Could not save tags for {sha256} after {MAX_ATTEMPTS} attempts.")


def handler(event, context):
    if not os.environ.get("DETECTOR_URL"):
        # Loud on purpose: the file stays PENDING until it is uploaded again with a detector configured.
        logger.error("DETECTOR_URL is not configured; skipping tagging")
        return {"skipped": "no detector"}

    if "frameKeys" in event:                      # from video_frames
        sha256, keys = event["sha256"], list(event["frameKeys"])[:int(os.environ.get("MAX_TAGGED_FRAMES", "60"))]
    else:                                         # EventBridge Object Created
        key = event["detail"]["object"]["key"]
        match = MEDIA_PATH_RE.match(key)
        if not match or match.group(1) != "images":
            return {"skipped": key}
        sha256, keys = match.group(2), [key]

    results = call_detector(keys)
    if "frameKeys" not in event and len(results) == 1 and results[0].get("error") == UNREADABLE:
        # A single image the detector cannot read is a corrupted upload, not a species-free photo.
        if reject_media(sha256, "it is not a readable image"):
            delete_rejected(keys[0], sha256)
        return {"sha256": sha256, "invalid": True}
    tags = save(sha256, results)
    logger.info("Tagged %s from %d image(s): %s", sha256, len(keys), tags)
    return {"sha256": sha256, "tags": tags}
