"""EventBridge (S3 Object Created, images/) -> compressed, aspect-preserving thumbnail.

Writes thumbnails/<sha256>.jpg and records its URL on the file item. It does not touch
the file's status, so it can run in parallel with the tagger. The upload has arrived, so
the record's expiry is cleared: a slow tagger can no longer let DynamoDB TTL delete it.
"""
import logging
import os

import boto3
from botocore.exceptions import ClientError
from imaging import (
    decode_image,
    encode_jpeg,
    make_thumbnail,
    object_url,
    parse_media_key,
    reject_upload,
    s3_object,
    thumbnail_key,
)

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")
table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])

MAX_SIZE = int(os.environ.get("THUMBNAIL_MAX_SIZE", "256"))
JPEG_QUALITY = int(os.environ.get("THUMBNAIL_JPEG_QUALITY", "75"))


def save_thumbnail(sha256, bucket, key, width, height):
    """Record the thumbnail on the file item; skip quietly if the item no longer exists."""
    try:
        table.update_item(
            Key={"PK": f"FILE#{sha256}", "SK": "META"},
            UpdateExpression=("SET thumbnailKey = :k, thumbnailUrl = :u, thumbnailWidth = :w, thumbnailHeight = :h "
                              "REMOVE expiresAt"),
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues={":k": key, ":u": object_url(bucket, key), ":w": width, ":h": height},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        logger.warning("No file record for %s; thumbnail kept but not linked", sha256)


def handler(event, context):
    bucket, key = s3_object(event)
    parsed = parse_media_key(key)
    if not parsed or parsed[0] != "images":
        logger.info("Skipping %s", key)
        return {"skipped": key}
    sha256 = parsed[1]

    original = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    try:
        thumbnail = make_thumbnail(decode_image(original), MAX_SIZE)
    except ValueError:
        # Not a readable image (corrupted, or another format under an image name): reject it.
        rejected = reject_upload(s3, bucket, key, sha256, "it is not a readable image")
        logger.warning("Unreadable image %s (rejected=%s)", key, rejected)
        return {"invalid": key}
    out_key = thumbnail_key(sha256)
    s3.put_object(Bucket=bucket, Key=out_key, Body=encode_jpeg(thumbnail, JPEG_QUALITY), ContentType="image/jpeg")

    height, width = thumbnail.shape[:2]
    save_thumbnail(sha256, bucket, out_key, width, height)
    logger.info("Thumbnail %s (%dx%d) for %s", out_key, width, height, key)
    return {"thumbnailKey": out_key, "width": width, "height": height}
