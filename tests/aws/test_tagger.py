import io
import json
import urllib.parse

import boto3
import pytest
from aws_helpers import load_function
from moto import mock_aws

BUCKET = "media"
SHA = "b" * 64


class FakeDetector:
    """Stands in for the Cloud Run detector: answers per image id from a lookup table."""

    def __init__(self, answers):
        self.answers, self.requests = answers, []

    def __call__(self, request, timeout):
        body = json.loads(request.data)
        self.requests.append({"url": request.full_url, "auth": request.get_header("Authorization"), "body": body})
        results = [{"id": i["id"], "model": "4.0.3a", **self.answers.get(i["id"], {"tags": {}, "animals": []})}
                   for i in body["images"]]
        return io.BytesIO(json.dumps({"results": results}).encode())


@pytest.fixture
def tagger(monkeypatch):
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-southeast-2"})
        table = boto3.resource("dynamodb").create_table(
            TableName="files",
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"},
                                  {"AttributeName": "SK", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        table.put_item(Item={"PK": f"FILE#{SHA}", "SK": "META", "sha256": SHA, "status": "PENDING", "fileType": "image",
                             "createdAt": "2026-10-27T01:00:00+00:00", "expiresAt": 123})
        for name, value in {"TABLE_NAME": "files", "MEDIA_BUCKET": BUCKET,
                            "DETECTOR_URL": "https://detector.example.run.app/"}.items():
            monkeypatch.setenv(name, value)
        module = load_function("tagger")
        monkeypatch.setattr(module.m2m, "get_access_token", lambda: "machine-token")
        yield module, table


def image_event(key):
    return {"source": "aws.s3", "detail-type": "Object Created", "detail": {"bucket": {"name": BUCKET}, "object": {"key": key}}}


def item(table):
    return table.get_item(Key={"PK": f"FILE#{SHA}", "SK": "META"})["Item"]


def test_image_is_tagged_through_the_detector(tagger, monkeypatch):
    module, table = tagger
    key = f"images/{SHA}.jpg"
    detector = FakeDetector({key: {"tags": {"fox": 2}, "animals": [
        {"species": "fox", "score": 0.94, "bbox": [0.1, 0.2, 0.3, 0.4]}, {"species": "fox", "score": 0.81, "bbox": [0.5, 0.5, 0.2, 0.2]}]}})
    monkeypatch.setattr(module.urllib.request, "urlopen", detector)

    assert module.handler(image_event(key), None) == {"sha256": SHA, "tags": {"fox": 2}}

    [request] = detector.requests
    assert request["url"] == "https://detector.example.run.app/detect"
    assert request["auth"] == "Bearer machine-token"
    [sent] = request["body"]["images"]
    link = urllib.parse.urlparse(sent["url"])
    assert sent["id"] == key and link.path == f"/{key}" and "X-Amz-Signature" in sent["url"]
    # The host the detector insists on; boto3's default (<bucket>.s3.amazonaws.com) made every request fail with 400.
    assert link.netloc == f"{BUCKET}.s3.ap-southeast-2.amazonaws.com"

    record = item(table)
    assert record["tags"] == {"fox": 2} and record["status"] == "READY" and "expiresAt" not in record
    assert record["GSI1PK"] == "FILE" and record["GSI1SK"] == "2026-10-27T01:00:00+00:00"
    assert record["modelVersion"] == "4.0.3a" and len(record["animals"]) == 2
    index = table.get_item(Key={"PK": "TAG#fox", "SK": f"0002#{SHA}"}).get("Item")
    assert index and index["sha256"] == SHA


def test_video_counts_the_most_seen_in_any_frame(tagger, monkeypatch):
    module, table = tagger
    frames = [f"frames/{SHA}/{n:04d}.jpg" for n in range(20)]
    answers = {frames[0]: {"tags": {"fox": 1}}, frames[1]: {"tags": {"fox": 2, "cat": 1}}, frames[17]: {"tags": {"fox": 1}}}
    detector = FakeDetector({k: {"animals": [], **v} for k, v in answers.items()})
    monkeypatch.setattr(module.urllib.request, "urlopen", detector)

    result = module.handler({"sha256": SHA, "frameKeys": frames}, None)

    assert result["tags"] == {"fox": 2, "cat": 1}
    assert [len(r["body"]["images"]) for r in detector.requests] == [4] * 5      # batches of 4: each request stays short
    record = item(table)
    assert record["status"] == "READY" and "animals" not in record              # boxes are kept for images only


def test_frames_beyond_the_limit_are_not_sent(tagger, monkeypatch):
    module, _ = tagger
    detector = FakeDetector({})
    monkeypatch.setattr(module.urllib.request, "urlopen", detector)
    monkeypatch.setenv("MAX_TAGGED_FRAMES", "5")
    module.handler({"sha256": SHA, "frameKeys": [f"frames/{SHA}/{n:04d}.jpg" for n in range(30)]}, None)
    assert sum(len(r["body"]["images"]) for r in detector.requests) == 5


def test_repeated_delivery_gives_the_same_tags(tagger, monkeypatch):
    module, table = tagger
    key = f"images/{SHA}.jpg"
    monkeypatch.setattr(module.urllib.request, "urlopen", FakeDetector({key: {"tags": {"cane toad": 3}, "animals": []}}))
    module.handler(image_event(key), None)
    module.handler(image_event(key), None)          # EventBridge may deliver twice: same result, version moves on
    assert item(table)["tags"] == {"cane toad": 3} and int(item(table)["tagVersion"]) == 2
    assert len(table.query(KeyConditionExpression="PK = :p", ExpressionAttributeValues={":p": "TAG#cane toad"})["Items"]) == 1


@pytest.mark.parametrize("event", [image_event("thumbnails/x.jpg"), image_event(f"videos/{SHA}.mp4")])
def test_other_objects_are_ignored(tagger, event):
    module, _ = tagger
    assert "skipped" in module.handler(event, None)


def test_without_a_detector_url_nothing_happens(tagger, monkeypatch):
    module, table = tagger
    monkeypatch.delenv("DETECTOR_URL")
    assert module.handler(image_event(f"images/{SHA}.jpg"), None) == {"skipped": "no detector"}
    assert item(table)["status"] == "PENDING"


def test_pet_descriptions_are_kept_for_the_lost_pet_search(tagger, monkeypatch):
    module, table = tagger
    key = f"images/{SHA}.jpg"
    cat = {"species": "cat", "score": 0.97, "bbox": [0.1, 0.1, 0.5, 0.5], "label": "domestic cat", "source": "speciesnet",
           "colour": "ginger", "colours": {"ginger": 0.78, "tabby": 0.11}, "breed": "domestic shorthair",
           "breeds": {"domestic shorthair": 0.9}, "embedding": "AAA="}
    monkeypatch.setattr(module.urllib.request, "urlopen", FakeDetector({key: {"tags": {"cat": 1}, "animals": [cat]}}))
    module.handler(image_event(key), None)
    [stored] = item(table)["animals"]
    assert stored["colour"] == "ginger" and float(stored["colours"]["ginger"]) == 0.78 and stored["embedding"] == "AAA="
    assert "label" not in stored and "source" not in stored


def test_detector_refusals_are_logged_with_the_reason(tagger, monkeypatch, caplog):
    import urllib.error
    module, table = tagger

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {},
                                     io.BytesIO(b'{"message": "not on the media bucket", "rejectedHost": "x.example"}'))

    monkeypatch.setattr(module.urllib.request, "urlopen", refuse)
    with pytest.raises(urllib.error.HTTPError), caplog.at_level("ERROR"):
        module.handler(image_event(f"images/{SHA}.jpg"), None)
    assert "HTTP 400" in caplog.text and "rejectedHost" in caplog.text
    assert item(table)["status"] == "PENDING"


def test_an_image_the_detector_cannot_read_is_rejected_as_corrupted(tagger, monkeypatch):
    module, table = tagger
    key = f"images/{SHA}.jpg"
    detector = FakeDetector({key: {"tags": {}, "animals": [], "error": "The image could not be processed."}})
    monkeypatch.setattr(module.urllib.request, "urlopen", detector)

    assert module.handler(image_event(key), None) == {"sha256": SHA, "invalid": True}

    record = item(table)
    assert record["status"] == "INVALID" and record["invalidReason"] == "it is not a readable image"
    assert "GSI1PK" not in record


def test_a_rejected_image_and_its_thumbnail_are_deleted(tagger, monkeypatch):
    # OpenCV could read it (so a thumbnail exists) but the detector cannot: only the tagger rejects it.
    module, table = tagger
    key, thumb = f"images/{SHA}.jpg", f"thumbnails/{SHA}.jpg"
    s3 = boto3.client("s3")
    for k in (key, thumb):
        s3.put_object(Bucket=BUCKET, Key=k, Body=b"x")
    table.update_item(Key={"PK": f"FILE#{SHA}", "SK": "META"}, UpdateExpression="SET thumbnailUrl = :u",
                      ExpressionAttributeValues={":u": f"https://{BUCKET}/{thumb}"})
    detector = FakeDetector({key: {"tags": {}, "animals": [], "error": "The image could not be processed."}})
    monkeypatch.setattr(module.urllib.request, "urlopen", detector)

    module.handler(image_event(key), None)

    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)
    assert item(table)["status"] == "INVALID" and "thumbnailUrl" not in item(table)


def test_the_image_is_deleted_even_if_the_thumbnail_function_rejected_it_first(tagger, monkeypatch):
    module, table = tagger
    key = f"images/{SHA}.jpg"
    s3 = boto3.client("s3")
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"x")
    table.update_item(Key={"PK": f"FILE#{SHA}", "SK": "META"}, UpdateExpression="SET #s = :i",
                      ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":i": "INVALID"})
    detector = FakeDetector({key: {"tags": {}, "animals": [], "error": "The image could not be processed."}})
    monkeypatch.setattr(module.urllib.request, "urlopen", detector)

    assert module.handler(image_event(key), None) == {"sha256": SHA, "invalid": True}

    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_a_download_failure_is_not_treated_as_corruption(tagger, monkeypatch):
    module, table = tagger
    key = f"images/{SHA}.jpg"
    detector = FakeDetector({key: {"tags": {}, "animals": [], "error": "Could not download the image."}})
    monkeypatch.setattr(module.urllib.request, "urlopen", detector)

    module.handler(image_event(key), None)

    assert item(table)["status"] != "INVALID"


def test_a_rejected_file_is_never_tagged_afterwards(tagger, monkeypatch):
    module, table = tagger
    table.update_item(Key={"PK": f"FILE#{SHA}", "SK": "META"}, UpdateExpression="SET #s = :i",
                      ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":i": "INVALID"})
    key = f"images/{SHA}.jpg"
    monkeypatch.setattr(module.urllib.request, "urlopen", FakeDetector({key: {"tags": {"fox": 1}, "animals": []}}))

    assert module.handler(image_event(key), None) == {"sha256": SHA, "tags": None}

    assert item(table)["status"] == "INVALID" and "tags" not in item(table)
