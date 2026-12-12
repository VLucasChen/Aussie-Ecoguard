"""Helpers shared by the thumbnail and video-frame functions.

Builds on a teammate's first version of the thumbnail module:
aspect-preserving resize with INTER_AREA and JPEG compression.
"""
import os
import re

import cv2
import numpy as np

# Uploads are stored as images/<sha256>.<ext> or videos/<sha256>.<ext> (see upload_init).
MEDIA_KEY_RE = re.compile(r"^(images|videos)/([0-9a-f]{64})\.[a-z0-9]+$")


def s3_object(event):
    """Bucket and key of an EventBridge "Object Created" event from S3."""
    detail = event["detail"]
    return detail["bucket"]["name"], detail["object"]["key"]


def parse_media_key(key):
    """Return (prefix, sha256) for an uploaded media key, or None for anything else."""
    match = MEDIA_KEY_RE.match(key)
    return (match.group(1), match.group(2)) if match else None


def object_url(bucket, key):
    region = os.environ.get("AWS_REGION", "ap-southeast-2")
    return f"https://{bucket}.s3.{region}.amazonaws.com/{key}"


def thumbnail_key(sha256):
    # Derived from the content hash, so a thumbnail URL maps straight back to its file.
    return f"thumbnails/{sha256}.jpg"


def decode_image(data):
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("The file is not a readable image.")
    return image


def make_thumbnail(image, max_side):
    """Shrink so the longer side is at most max_side, keeping the aspect ratio (never upscales)."""
    height, width = image.shape[:2]
    if width <= 0 or height <= 0:
        raise ValueError("Invalid image dimensions.")
    scale = min(max_side / width, max_side / height, 1.0)
    if scale == 1.0:
        return image
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA)


def encode_jpeg(image, quality):
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("JPEG encoding failed.")
    return buffer.tobytes()


def reject_upload(s3, bucket, key, sha256, reason):
    """The upload is not usable media: mark its record INVALID and delete the stored objects.

    The objects are deleted even when another function marked the record first. Corruption is
    permanent, so this returns normally (an error would only make Lambda retry).
    """
    from eco_common.files import reject_media
    if reject_media(sha256, reason):
        delete_media(s3, bucket, key, sha256)
        return True
    return False


def delete_media(s3, bucket, key, sha256):
    """Delete a rejected upload and, for an image, its thumbnail (a missing key is not an error).

    A video is rejected before any frame or thumbnail is written, so only the video goes.
    """
    keys = [key, thumbnail_key(sha256)] if key.startswith("images/") else [key]
    s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in keys], "Quiet": True})
