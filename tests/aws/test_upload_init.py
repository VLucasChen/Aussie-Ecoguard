import base64
import hashlib
import json
import urllib.parse

import boto3
import pytest
from moto import mock_aws

from aws_helpers import api_event, load_function

VERIFIED = {"sub": "user-1", "email_verified": "true"}
SHA = hashlib.sha256(b"a fox photo").hexdigest()


@pytest.fixture
def upload(monkeypatch):
    with mock_aws():
        boto3.client("s3").create_bucket(
            Bucket="media", CreateBucketConfiguration={"LocationConstraint": "ap-southeast-2"})
        table = boto3.resource("dynamodb").create_table(
            TableName="files",
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"},
                                  {"AttributeName": "SK", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setenv("TABLE_NAME", "files")
        monkeypatch.setenv("MEDIA_BUCKET", "media")
        yield load_function("upload_init"), table


def call(module, body, claims=VERIFIED):
    response = module.handler(api_event(body, claims), None)
    return response["statusCode"], json.loads(response["body"])


def image(sha=SHA, content_type="image/jpeg", size=1234):
    return {"sha256": sha, "contentType": content_type, "size": size, "fileName": "fox.jpg"}


def test_new_image_gets_presigned_url_with_checksum(upload):
    module, table = upload
    status, body = call(module, image())

    assert status == 201
    assert body["duplicate"] is False
    assert body["key"] == f"images/{SHA}.jpg"
    checksum = base64.b64encode(bytes.fromhex(SHA)).decode()
    assert body["headers"] == {"Content-Type": "image/jpeg", "x-amz-checksum-sha256": checksum}
    query = urllib.parse.parse_qs(urllib.parse.urlparse(body["uploadUrl"]).query)
    assert "x-amz-checksum-sha256" in query["X-Amz-SignedHeaders"][0]

    item = table.get_item(Key={"PK": f"FILE#{SHA}", "SK": "META"})["Item"]
    assert item["status"] == "PENDING"
    assert item["fileType"] == "image"
    assert item["ownerSub"] == "user-1"
    assert item["fileUrl"].endswith(f"/images/{SHA}.jpg")


def test_video_goes_to_videos_prefix(upload):
    module, _ = upload
    status, body = call(module, image(content_type="video/mp4"))
    assert status == 201
    assert body["key"] == f"videos/{SHA}.mp4"


def test_pending_upload_can_be_retried(upload):
    module, _ = upload
    assert call(module, image())[0] == 201
    assert call(module, image())[0] == 201


def test_uploaded_file_is_reported_as_duplicate(upload):
    module, table = upload
    call(module, image())
    table.update_item(Key={"PK": f"FILE#{SHA}", "SK": "META"},
                      UpdateExpression="SET #s = :ready", ExpressionAttributeNames={"#s": "status"},
                      ExpressionAttributeValues={":ready": "READY"})

    status, body = call(module, image())
    assert status == 409
    assert body["duplicate"] is True
    assert body["fileUrl"].endswith(f"/images/{SHA}.jpg")


def test_arrived_upload_still_being_tagged_is_a_duplicate(upload):
    module, table = upload
    call(module, image())
    # The thumbnail function clears the expiry once the object is in S3; status is still PENDING.
    table.update_item(Key={"PK": f"FILE#{SHA}", "SK": "META"}, UpdateExpression="REMOVE expiresAt")
    status, body = call(module, image())
    assert status == 409 and body["duplicate"] is True


def test_file_left_untagged_for_a_while_can_be_uploaded_again(upload):
    module, table = upload
    key = {"PK": f"FILE#{SHA}", "SK": "META"}
    call(module, image())
    table.update_item(Key=key, UpdateExpression="REMOVE expiresAt")        # the object arrived, tagging never finished
    assert call(module, image())[0] == 409                                  # still fresh: probably being tagged
    table.update_item(Key=key, UpdateExpression="SET createdAt = :old",
                      ExpressionAttributeValues={":old": "2026-01-01T00:00:00+00:00"})
    status, body = call(module, image())
    assert status == 201 and body["duplicate"] is False
    assert table.get_item(Key=key)["Item"]["createdAt"] > "2026-10-01"      # a new record, with a new expiry
    assert "expiresAt" in table.get_item(Key=key)["Item"]


def test_stale_file_with_tags_or_ready_is_never_replaced(upload):
    module, table = upload
    key = {"PK": f"FILE#{SHA}", "SK": "META"}
    call(module, image())
    table.update_item(Key=key, UpdateExpression="REMOVE expiresAt SET createdAt = :old, tags = :t",
                      ExpressionAttributeValues={":old": "2026-01-01T00:00:00+00:00", ":t": {"fox": 1}})
    assert call(module, image())[0] == 409                                  # hand-tagged: keep it
    table.update_item(Key=key, UpdateExpression="REMOVE tags SET #s = :ready", ExpressionAttributeNames={"#s": "status"},
                      ExpressionAttributeValues={":ready": "READY"})
    assert call(module, image())[0] == 409                                  # READY: a real duplicate


@pytest.mark.parametrize("visibility, expected", [(None, "public"), ("private", "private"), ("PUBLIC", "public")])
def test_visibility_defaults_to_public(upload, visibility, expected):
    module, table = upload
    body = image() if visibility is None else {**image(), "visibility": visibility}
    assert call(module, body)[0] == 201
    assert table.get_item(Key={"PK": f"FILE#{SHA}", "SK": "META"})["Item"]["visibility"] == expected


def test_unknown_visibility_is_rejected(upload):
    module, _ = upload
    assert call(module, {**image(), "visibility": "friends"})[0] == 400


def test_unverified_email_cannot_upload(upload):
    module, _ = upload
    status, _ = call(module, image(), claims={"sub": "user-1", "email_verified": "false"})
    assert status == 403


@pytest.mark.parametrize("body, expected", [
    (image(sha="xyz"), 400),
    (image(sha=SHA.upper()[:63]), 400),
    (image(content_type="application/pdf"), 415),
    (image(size=0), 400),
    (image(size=10**12), 400),
    ("not json", 400),
])
def test_invalid_input_is_rejected(upload, body, expected):
    module, _ = upload
    assert call(module, body)[0] == expected


# ------------------------------------------------------------------ security: duplicate disclosure
def test_duplicate_of_private_file_does_not_expose_other_users_urls(upload):
    module, table = upload
    status, _ = call(module, {**image(), "visibility": "private"})
    assert status == 201
    table.update_item(Key={"PK": f"FILE#{SHA}", "SK": "META"},
                      UpdateExpression="SET #s = :ready",
                      ExpressionAttributeNames={"#s": "status"},
                      ExpressionAttributeValues={":ready": "READY"})
    status, body = call(module, image(), claims={"sub": "other-user", "email_verified": "true"})
    assert status == 409 and body["duplicate"] is True
    assert "fileUrl" not in body and "thumbnailUrl" not in body


def test_another_user_cannot_take_ownership_of_pending_upload(upload):
    module, table = upload
    assert call(module, {**image(), "visibility": "private"})[0] == 201
    status, body = call(module, image(), claims={"sub": "other-user", "email_verified": "true"})
    assert status == 409 and body["duplicate"] is True
    assert "fileUrl" not in body and "thumbnailUrl" not in body
    item = table.get_item(Key={"PK": f"FILE#{SHA}", "SK": "META"})["Item"]
    assert item["ownerSub"] == "user-1" and item["visibility"] == "private"


def test_bmp_images_are_accepted(upload):
    module, _ = upload
    status, body = call(module, image(content_type="image/bmp"))
    assert status == 201 and body["key"] == f"images/{SHA}.bmp"


def status_call(module, sha, claims=VERIFIED):
    event = {"httpMethod": "GET", "resource": "/uploads/{sha256}", "pathParameters": {"sha256": sha},
             "requestContext": {"authorizer": {"claims": claims}}}
    response = module.handler(event, None)
    return response["statusCode"], json.loads(response["body"])


def test_uploading_a_known_corrupted_file_is_refused(upload):
    module, table = upload
    call(module, image())
    table.update_item(Key={"PK": f"FILE#{SHA}", "SK": "META"},
                      UpdateExpression="SET #s = :i, invalidReason = :r",
                      ExpressionAttributeNames={"#s": "status"},
                      ExpressionAttributeValues={":i": "INVALID", ":r": "it is not a readable image"})

    for claims in (VERIFIED, {"sub": "user-2", "email_verified": "true"}):
        status, body = call(module, image(), claims)
        assert status == 422 and body["invalid"] is True
        assert body["message"] == "This file was rejected: it is not a readable image."


def test_upload_status_is_reported_to_the_owner(upload):
    module, table = upload
    call(module, image())
    assert status_call(module, SHA) == (200, {"sha256": SHA, "status": "PENDING"})

    table.update_item(Key={"PK": f"FILE#{SHA}", "SK": "META"},
                      UpdateExpression="SET #s = :i, invalidReason = :r",
                      ExpressionAttributeNames={"#s": "status"},
                      ExpressionAttributeValues={":i": "INVALID", ":r": "it is not a readable image"})
    status, body = status_call(module, SHA)
    assert status == 200 and body["status"] == "INVALID" and "not a readable image" in body["message"]

    table.update_item(Key={"PK": f"FILE#{SHA}", "SK": "META"},
                      UpdateExpression="SET #s = :r, tags = :t",
                      ExpressionAttributeNames={"#s": "status"},
                      ExpressionAttributeValues={":r": "READY", ":t": {"fox": 2}})
    assert status_call(module, SHA) == (200, {"sha256": SHA, "status": "READY", "tags": {"fox": 2}})


@pytest.mark.parametrize("sha", [SHA, "not-a-hash", "0" * 64])
def test_upload_status_does_not_reveal_other_peoples_uploads(upload, sha):
    module, _ = upload
    call(module, image())
    other = {"sub": "user-2", "email_verified": "true"}
    assert status_call(module, sha, other)[0] == 404
    if sha != SHA:
        assert status_call(module, sha)[0] == 404
