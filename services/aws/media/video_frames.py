"""EventBridge (S3 Object Created, videos/) -> one frame every 10 seconds, plus a thumbnail.

Frames are written to frames/<sha256>/<n>.jpg (frame n is at n * 10 s) and listed on the
file item, so the tagger can run the image model on them. The first frame also becomes
the video's thumbnail. Builds on a teammate's first version of the thumbnail module.
"""
import json
import logging
import math
import os

import boto3
import cv2
from botocore.exceptions import ClientError
from imaging import encode_jpeg, make_thumbnail, object_url, parse_media_key, reject_upload, s3_object, thumbnail_key

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")
lambda_client = boto3.client("lambda")
table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])

FRAME_INTERVAL_SECONDS = 10
MAX_FRAMES = int(os.environ.get("MAX_FRAMES", "360"))   # one hour of video
FRAME_JPEG_QUALITY = int(os.environ.get("FRAME_JPEG_QUALITY", "85"))
THUMBNAIL_MAX_SIZE = int(os.environ.get("THUMBNAIL_MAX_SIZE", "256"))
THUMBNAIL_JPEG_QUALITY = int(os.environ.get("THUMBNAIL_JPEG_QUALITY", "75"))


def iter_frames(path, interval_seconds=FRAME_INTERVAL_SECONDS, max_frames=MAX_FRAMES):
    """Yield (seconds, frame) for one frame per interval.

    Frames in between are only grabbed, not decoded into images, which keeps long videos
    fast; frames are yielded one by one so memory stays flat.
    """
    capture = cv2.VideoCapture(path)
    if not capture.isOpened():
        raise ValueError("Could not open the video.")
    try:
        fps = capture.get(cv2.CAP_PROP_FPS)
        if not fps or math.isnan(fps) or fps <= 0:
            raise ValueError("Could not determine the video frame rate.")
        step = max(1, round(fps * interval_seconds))
        index = yielded = 0
        while yielded < max_frames and capture.grab():
            if index % step == 0:
                ok, frame = capture.retrieve()
                if ok:
                    yield index / fps, frame
                    yielded += 1
            index += 1
    finally:
        capture.release()


def save_frames(sha256, bucket, frame_keys, thumb_key):
    try:
        table.update_item(
            Key={"PK": f"FILE#{sha256}", "SK": "META"},
            UpdateExpression=("SET frameKeys = :f, frameCount = :n, frameIntervalSeconds = :i, "
                              "thumbnailKey = :k, thumbnailUrl = :u REMOVE expiresAt"),
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues={":f": frame_keys, ":n": len(frame_keys), ":i": FRAME_INTERVAL_SECONDS,
                                       ":k": thumb_key, ":u": object_url(bucket, thumb_key)},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        logger.warning("No file record for %s; frames kept but not linked", sha256)


def handler(event, context):
    bucket, key = s3_object(event)
    parsed = parse_media_key(key)
    if not parsed or parsed[0] != "videos":
        logger.info("Skipping %s", key)
        return {"skipped": key}
    sha256 = parsed[1]

    local_path = f"/tmp/{os.path.basename(key)}"
    s3.download_file(bucket, key, local_path)
    frame_keys, thumb_key = [], thumbnail_key(sha256)
    try:
        for n, (_seconds, frame) in enumerate(iter_frames(local_path)):
            frame_key = f"frames/{sha256}/{n:04d}.jpg"
            s3.put_object(Bucket=bucket, Key=frame_key, Body=encode_jpeg(frame, FRAME_JPEG_QUALITY),
                          ContentType="image/jpeg")
            frame_keys.append(frame_key)
            if n == 0:
                thumbnail = make_thumbnail(frame, THUMBNAIL_MAX_SIZE)
                s3.put_object(Bucket=bucket, Key=thumb_key, Body=encode_jpeg(thumbnail, THUMBNAIL_JPEG_QUALITY),
                              ContentType="image/jpeg")
    except ValueError:
        frame_keys = []        # the video could not be opened or decoded
    finally:
        if os.path.exists(local_path):
            os.remove(local_path)

    if not frame_keys:
        # Corruption is permanent: reject the upload instead of failing (and being retried) forever.
        rejected = reject_upload(s3, bucket, key, sha256, "it is not a readable video")
        logger.warning("No readable frames in %s (rejected=%s)", key, rejected)
        return {"invalid": key}
    save_frames(sha256, bucket, frame_keys, thumb_key)
    logger.info("Extracted %d frames from %s", len(frame_keys), key)
    if os.environ.get("TAGGER_FUNCTION"):
        # Tag the frames asynchronously; Lambda retries the tagger if it fails.
        lambda_client.invoke(FunctionName=os.environ["TAGGER_FUNCTION"], InvocationType="Event",
                             Payload=json.dumps({"sha256": sha256, "frameKeys": frame_keys}).encode())
    return {"frameCount": len(frame_keys), "thumbnailKey": thumb_key}
