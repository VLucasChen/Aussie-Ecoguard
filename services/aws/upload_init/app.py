"""POST /uploads: check a file's SHA-256 for duplicates and return a presigned S3 upload URL.

The browser hashes the file and sends {"sha256", "contentType", "size", "fileName"}.
The URL is signed with the checksum, so S3 rejects any upload whose content does not
match it: deduplication relies on the real content, not on the name or size.
"""
import base64
import os
import re
import time
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from eco_common.http import email_verified, json_response, parse_json_body, user_claims

s3 = boto3.client("s3", config=Config(signature_version="s3v4"))
table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# Content type -> (S3 prefix, file extension, file type stored in the DB).
# The final prefix is chosen here, so files are never moved after upload.
ALLOWED_TYPES = {
    "image/jpeg": ("images", "jpg", "image"),
    "image/png": ("images", "png", "image"),
    "image/webp": ("images", "webp", "image"),
    "image/bmp": ("images", "bmp", "image"),
    "video/mp4": ("videos", "mp4", "video"),
    "video/quicktime": ("videos", "mov", "video"),
    "video/x-msvideo": ("videos", "avi", "video"),
}


def object_url(key):
    """Canonical (unsigned) S3 URL stored in the database."""
    region = os.environ.get("AWS_REGION", "ap-southeast-2")
    return f"https://{os.environ['MEDIA_BUCKET']}.s3.{region}.amazonaws.com/{key}"


def invalid_message(record):
    return f"This file was rejected: {record.get('invalidReason') or 'it is not a valid image or video'}."


def upload_status(event):
    """GET /uploads/{sha256}: where the uploader's file is in processing (owner only)."""
    sha256 = str((event.get("pathParameters") or {}).get("sha256", "")).lower()
    claims = user_claims(event)
    record = table.get_item(Key={"PK": f"FILE#{sha256}", "SK": "META"}, ConsistentRead=True).get("Item") \
        if SHA256_RE.match(sha256) else None
    # Unknown and not-yours look the same: no way to probe for other people's uploads.
    if not record or not claims.get("sub") or record.get("ownerSub") != claims["sub"]:
        return json_response(404, {"message": "No upload with this hash."})
    body = {"sha256": sha256, "status": record.get("status", "PENDING")}
    if record.get("status") == "INVALID":
        body["message"] = invalid_message(record)
    if record.get("status") == "READY":
        body["tags"] = {k: int(v) for k, v in (record.get("tags") or {}).items()}
    return json_response(200, body)


def handler(event, context):
    if event.get("httpMethod") == "GET":
        return upload_status(event)
    claims = user_claims(event)
    if os.environ.get("REQUIRE_VERIFIED_EMAIL", "true") == "true" and not email_verified(claims):
        return json_response(403, {"message": "Verify your email address before uploading."})

    data = parse_json_body(event)
    if data is None:
        return json_response(400, {"message": "Request body must be a JSON object."})

    sha256 = str(data.get("sha256", "")).strip().lower()
    content_type = str(data.get("contentType", "")).strip().lower()
    file_name = str(data.get("fileName", "")).strip()[:255]
    try:
        size = int(data.get("size", 0))
    except (TypeError, ValueError):
        size = 0
    max_bytes = int(os.environ.get("MAX_UPLOAD_BYTES", str(500 * 1024 * 1024)))

    if not SHA256_RE.match(sha256):
        return json_response(400, {"message": "sha256 must be 64 lowercase hex characters."})
    if content_type not in ALLOWED_TYPES:
        return json_response(415, {"message": f"Unsupported file type: {content_type or 'missing'}.",
                                   "allowed": sorted(ALLOWED_TYPES)})
    if not 0 < size <= max_bytes:
        return json_response(400, {"message": f"size must be between 1 and {max_bytes} bytes."})
    # Public sightings are searchable by signed-in users; private uploads are owner-only.
    visibility = str(data.get("visibility", "public")).strip().lower()
    if visibility not in ("public", "private"):
        return json_response(400, {"message": 'visibility must be "public" or "private".'})

    prefix, extension, file_type = ALLOWED_TYPES[content_type]
    key = f"{prefix}/{sha256}.{extension}"
    now = int(time.time())

    item = {
        "PK": f"FILE#{sha256}",
        "SK": "META",
        "sha256": sha256,
        "status": "PENDING",
        "fileType": file_type,
        "contentType": content_type,
        "fileName": file_name,
        "size": size,
        "s3Key": key,
        "fileUrl": object_url(key),
        "ownerSub": claims.get("sub", ""),
        "visibility": visibility,
        "createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        # A pending record that is never uploaded expires through DynamoDB TTL.
        "expiresAt": now + int(os.environ.get("PENDING_TTL_SECONDS", "3600")),
    }
    try:
        # Only a file that was never uploaded, whose upload never arrived, or that has sat
        # untagged for a while can be (re)started. The media functions clear expiresAt as soon
        # as the object lands in S3, so without the last case a file whose tagging failed (say
        # the detector was down) could never be retried: uploading it again re-runs the
        # thumbnail and tagger functions on the same content.
        stale = (datetime.now(timezone.utc) - timedelta(seconds=int(os.environ.get("STALE_PENDING_SECONDS", "600")))
                 ).isoformat(timespec="seconds")
        table.put_item(
            Item=item,
            # Only the original uploader may retry a PENDING record. Otherwise a
            # second account could overwrite ownerSub for an identical SHA-256.
            ConditionExpression=("attribute_not_exists(PK) OR (#status = :pending AND ownerSub = :owner "
                                 "AND (attribute_exists(expiresAt) OR "
                                 "(createdAt < :stale AND attribute_not_exists(tags))))"),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":pending": "PENDING", ":stale": stale, ":owner": claims.get("sub", "")},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        existing = table.get_item(Key={"PK": item["PK"], "SK": "META"}, ConsistentRead=True).get("Item", {})
        if existing.get("status") == "INVALID":
            # The same bytes were uploaded before and were not usable media (a corrupted image).
            return json_response(422, {"invalid": True, "message": invalid_message(existing)})
        # A content hash is global for deduplication, but the response must not
        # expose another user's *private* media metadata, even on a collision.
        permitted = (existing.get("visibility") == "public" or
                     (claims.get("sub") and existing.get("ownerSub") == claims["sub"]))
        duplicate = {"duplicate": True, "message": "This file has already been uploaded."}
        if permitted:
            duplicate.update(fileUrl=existing.get("fileUrl"), thumbnailUrl=existing.get("thumbnailUrl"))
        return json_response(409, duplicate)

    checksum = base64.b64encode(bytes.fromhex(sha256)).decode()
    expires_in = int(os.environ.get("UPLOAD_URL_TTL_SECONDS", "900"))
    upload_url = s3.generate_presigned_url(
        "put_object",
        Params={
            "Bucket": os.environ["MEDIA_BUCKET"],
            "Key": key,
            "ContentType": content_type,
            "ChecksumSHA256": checksum,
        },
        ExpiresIn=expires_in,
    )
    return json_response(201, {
        "duplicate": False,
        "uploadUrl": upload_url,
        "method": "PUT",
        # The browser must send exactly these headers with the PUT request.
        "headers": {"Content-Type": content_type, "x-amz-checksum-sha256": checksum},
        "key": key,
        "fileUrl": item["fileUrl"],
        "expiresIn": expires_in,
    })
