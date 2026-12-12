import hashlib
import importlib
import json
import sys

import boto3
import cv2
import numpy as np
import pytest
from aws_helpers import ROOT
from moto import mock_aws

MEDIA_DIR = ROOT / "services" / "aws" / "media"
BUCKET = "media"


def sample_image(width, height):
    """A gradient image, so JPEG compression has real content to work with."""
    x = np.linspace(0, 255, width, dtype=np.uint8)
    y = np.linspace(0, 255, height, dtype=np.uint8)
    image = np.zeros((height, width, 3), dtype=np.uint8)
    image[..., 0] = x[None, :]
    image[..., 1] = y[:, None]
    image[..., 2] = 128
    return image


def s3_event(key):
    return {"source": "aws.s3", "detail-type": "Object Created",
            "detail": {"bucket": {"name": BUCKET}, "object": {"key": key}}}


@pytest.fixture
def media(monkeypatch):
    monkeypatch.syspath_prepend(str(MEDIA_DIR))
    with mock_aws():
        s3 = boto3.client("s3")
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-southeast-2"})
        table = boto3.resource("dynamodb").create_table(
            TableName="files",
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"},
                                  {"AttributeName": "SK", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setenv("TABLE_NAME", "files")
        for name in ("imaging", "thumbnail", "video_frames"):
            sys.modules.pop(name, None)
        yield s3, table, importlib.import_module("thumbnail"), importlib.import_module("video_frames")


def put_upload(s3, table, prefix, extension, data, status="PENDING"):
    sha = hashlib.sha256(data).hexdigest()
    key = f"{prefix}/{sha}.{extension}"
    s3.put_object(Bucket=BUCKET, Key=key, Body=data)
    table.put_item(Item={"PK": f"FILE#{sha}", "SK": "META", "status": status, "expiresAt": 123})
    return sha, key


def test_make_thumbnail_keeps_aspect_ratio_and_never_upscales(monkeypatch):
    monkeypatch.syspath_prepend(str(MEDIA_DIR))
    from imaging import make_thumbnail
    assert make_thumbnail(sample_image(1200, 600), 256).shape[:2] == (128, 256)
    assert make_thumbnail(sample_image(300, 900), 256).shape[:2] == (256, 85)
    assert make_thumbnail(sample_image(100, 50), 256).shape[:2] == (50, 100)


def test_image_thumbnail_is_smaller_and_linked_to_the_file(media):
    s3, table, thumbnail, _ = media
    ok, original = cv2.imencode(".jpg", sample_image(1200, 600), [cv2.IMWRITE_JPEG_QUALITY, 95])
    sha, key = put_upload(s3, table, "images", "jpg", original.tobytes())

    result = thumbnail.handler(s3_event(key), None)

    stored = s3.get_object(Bucket=BUCKET, Key=f"thumbnails/{sha}.jpg")["Body"].read()
    decoded = cv2.imdecode(np.frombuffer(stored, np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape[:2] == (128, 256)
    assert len(stored) < len(original.tobytes())
    assert result == {"thumbnailKey": f"thumbnails/{sha}.jpg", "width": 256, "height": 128}

    item = table.get_item(Key={"PK": f"FILE#{sha}", "SK": "META"})["Item"]
    assert item["thumbnailUrl"] == f"https://{BUCKET}.s3.ap-southeast-2.amazonaws.com/thumbnails/{sha}.jpg"
    assert item["status"] == "PENDING"   # status belongs to the tagger
    assert "expiresAt" not in item       # the upload arrived, so TTL must not delete the record


@pytest.mark.parametrize("key", ["thumbnails/abc.jpg", "frames/abc/0000.jpg", "videos/" + "a" * 64 + ".mp4"])
def test_thumbnail_ignores_other_objects(media, key):
    _, _, thumbnail, _ = media
    assert thumbnail.handler(s3_event(key), None) == {"skipped": key}


def test_video_gets_one_frame_every_10_seconds(media, tmp_path):
    s3, table, _, video_frames = media
    path = tmp_path / "clip.mp4"
    fps, seconds = 5, 25
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (160, 120))
    for i in range(fps * seconds):
        frame = sample_image(160, 120)
        frame[..., 2] = (i * 2) % 256
        writer.write(frame)
    writer.release()
    sha, key = put_upload(s3, table, "videos", "mp4", path.read_bytes())

    result = video_frames.handler(s3_event(key), None)

    # 25 s of video -> frames at 0 s, 10 s and 20 s.
    expected = [f"frames/{sha}/{n:04d}.jpg" for n in range(3)]
    assert result == {"frameCount": 3, "thumbnailKey": f"thumbnails/{sha}.jpg"}
    for frame_key in expected + [f"thumbnails/{sha}.jpg"]:
        s3.head_object(Bucket=BUCKET, Key=frame_key)
    item = table.get_item(Key={"PK": f"FILE#{sha}", "SK": "META"})["Item"]
    assert item["frameKeys"] == expected
    assert item["frameCount"] == 3
    assert item["frameIntervalSeconds"] == 10
    assert "expiresAt" not in item


def record(table, sha):
    return table.get_item(Key={"PK": f"FILE#{sha}", "SK": "META"})["Item"]


def object_exists(s3, key):
    return "Contents" in s3.list_objects_v2(Bucket=BUCKET, Prefix=key)


def test_unreadable_video_is_rejected_not_retried_forever(media):
    s3, table, _, video_frames = media
    sha, key = put_upload(s3, table, "videos", "mp4", b"not a video")

    assert video_frames.handler(s3_event(key), None) == {"invalid": key}   # returns: a retry would never succeed

    item = record(table, sha)
    assert item["status"] == "INVALID" and item["invalidReason"] == "it is not a readable video"
    assert item["expiresAt"] > 123                                          # cleaned up by TTL after a day
    assert not object_exists(s3, key)


def test_corrupted_image_is_rejected_and_removed(media):
    s3, table, thumbnail, _ = media
    sha, key = put_upload(s3, table, "images", "jpg", b"\xff\xd8\xff garbage, not really a jpeg")

    assert thumbnail.handler(s3_event(key), None) == {"invalid": key}

    item = record(table, sha)
    assert item["status"] == "INVALID" and item["invalidReason"] == "it is not a readable image"
    assert "GSI1PK" not in item and "thumbnailUrl" not in item
    assert not object_exists(s3, key) and not object_exists(s3, f"thumbnails/{sha}.jpg")


def test_an_image_that_was_already_tagged_is_not_rejected(media):
    s3, table, thumbnail, _ = media
    sha, key = put_upload(s3, table, "images", "jpg", b"unreadable to OpenCV")
    table.update_item(Key={"PK": f"FILE#{sha}", "SK": "META"}, UpdateExpression="SET tags = :t",
                      ExpressionAttributeValues={":t": {"fox": 1}})

    thumbnail.handler(s3_event(key), None)

    assert record(table, sha)["status"] == "PENDING" and object_exists(s3, key)


def test_a_corrupted_image_is_deleted_even_if_the_tagger_rejected_it_first(media):
    s3, table, thumbnail, _ = media
    sha, key = put_upload(s3, table, "images", "jpg", b"garbage", status="INVALID")

    assert thumbnail.handler(s3_event(key), None) == {"invalid": key}

    assert not object_exists(s3, key)
    assert record(table, sha)["expiresAt"] == 123                       # the tagger's expiry is left alone


def test_a_thumbnail_made_after_the_tagger_rejected_the_image_is_removed(media):
    # OpenCV can read the file but the detector could not, and the tagger finished first.
    s3, table, thumbnail, _ = media
    ok, jpg = cv2.imencode(".jpg", sample_image(400, 300))
    sha, key = put_upload(s3, table, "images", "jpg", jpg.tobytes(), status="INVALID")

    assert thumbnail.handler(s3_event(key), None) == {"invalid": key}

    assert not object_exists(s3, key) and not object_exists(s3, f"thumbnails/{sha}.jpg")
    item = record(table, sha)
    assert item["expiresAt"] == 123 and "thumbnailUrl" not in item     # the rejected record still expires


def test_a_thumbnail_without_a_record_is_kept(media):
    s3, table, thumbnail, _ = media
    ok, jpg = cv2.imencode(".jpg", sample_image(400, 300))
    sha, key = put_upload(s3, table, "images", "jpg", jpg.tobytes())
    table.delete_item(Key={"PK": f"FILE#{sha}", "SK": "META"})

    assert thumbnail.handler(s3_event(key), None)["thumbnailKey"] == f"thumbnails/{sha}.jpg"

    assert object_exists(s3, key) and object_exists(s3, f"thumbnails/{sha}.jpg")


def test_bmp_images_get_thumbnails(media):
    s3, table, thumbnail, _ = media
    ok, bmp = cv2.imencode(".bmp", sample_image(1200, 600))
    sha, key = put_upload(s3, table, "images", "bmp", bmp.tobytes())

    result = thumbnail.handler(s3_event(key), None)

    assert result == {"thumbnailKey": f"thumbnails/{sha}.jpg", "width": 256, "height": 128}
    assert record(table, sha)["status"] == "PENDING"


def test_video_frames_hand_over_to_the_tagger(media, tmp_path, monkeypatch):
    s3, table, _, video_frames = media
    path = tmp_path / "clip.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 5, (160, 120))
    for _ in range(5 * 12):
        writer.write(sample_image(160, 120))
    writer.release()
    sha, key = put_upload(s3, table, "videos", "mp4", path.read_bytes())
    calls = []
    monkeypatch.setenv("TAGGER_FUNCTION", "tagger-fn")
    monkeypatch.setattr(video_frames.lambda_client, "invoke", lambda **kwargs: calls.append(kwargs))

    video_frames.handler(s3_event(key), None)

    [call] = calls
    assert call["FunctionName"] == "tagger-fn" and call["InvocationType"] == "Event"
    assert json.loads(call["Payload"]) == {"sha256": sha, "frameKeys": [f"frames/{sha}/0000.jpg", f"frames/{sha}/0001.jpg"]}
