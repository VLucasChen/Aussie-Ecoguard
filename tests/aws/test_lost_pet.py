import base64
import json
import struct
from datetime import date, datetime, timezone
from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from aws_helpers import api_event, load_function

BUCKET = "media"
NOW = datetime(2026, 10, 27, 3, 0, tzinfo=timezone.utc)


def embedding(*values):
    vector = list(values) + [0.0] * (512 - len(values))
    norm = sum(v * v for v in vector) ** 0.5
    return base64.b64encode(struct.pack("<512e", *(v / norm for v in vector))).decode()


GINGER_CAT = {"species": "cat", "score": 0.97, "bbox": [0.1, 0.1, 0.4, 0.4], "colour": "ginger",
              "colours": {"ginger": 0.78, "tabby": 0.11, "cream": 0.1}, "breed": "domestic shorthair",
              "breeds": {"domestic shorthair": 0.7, "burmese": 0.2}, "embedding": embedding(1, 0.2)}
BLACK_CAT = {**GINGER_CAT, "colour": "black", "colours": {"black": 0.9, "black and white": 0.05},
             "embedding": embedding(0.2, 1)}
RED_KELPIE = {"species": "dog", "score": 0.95, "bbox": [0, 0, 1, 1], "colour": "red",
              "colours": {"red": 0.6, "brown": 0.3}, "breed": "kelpie", "breeds": {"kelpie": 0.81},
              "embedding": embedding(0, 0, 1)}
FOX = {"species": "fox", "score": 0.9, "bbox": [0, 0, 1, 1]}


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-southeast-2"})
        table = boto3.resource("dynamodb").create_table(
            TableName="files",
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("PK", "SK", "GSI1PK", "GSI1SK")],
            GlobalSecondaryIndexes=[{"IndexName": "GSI1", "Projection": {"ProjectionType": "ALL"},
                                     "KeySchema": [{"AttributeName": "GSI1PK", "KeyType": "HASH"},
                                                   {"AttributeName": "GSI1SK", "KeyType": "RANGE"}]}],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setenv("TABLE_NAME", "files")
        monkeypatch.setenv("MEDIA_BUCKET", BUCKET)
        from eco_common import files

        def add(n, animals, created, visibility="public"):
            digest = f"{n:064x}"
            item = json.loads(json.dumps({
                "PK": f"FILE#{digest}", "SK": "META", "sha256": digest, "status": "READY", "fileType": "image",
                "s3Key": f"images/{digest}.jpg", "thumbnailKey": f"thumbnails/{digest}.jpg", "visibility": visibility,
                "createdAt": created, "GSI1PK": "FILE", "GSI1SK": created, "animals": animals}), parse_float=Decimal)
            table.put_item(Item=item)
            tags = {}
            for a in animals:
                tags[a["species"]] = tags.get(a["species"], 0) + 1
            files.write_tags(item, tags)
            return digest

        ids = {
            "ginger": add(1, [GINGER_CAT, FOX], "2026-10-26T01:00:00+00:00"),
            "black": add(2, [BLACK_CAT], "2026-10-25T01:00:00+00:00"),
            "kelpie": add(3, [RED_KELPIE], "2026-10-20T01:00:00+00:00"),
            "private": add(4, [GINGER_CAT], "2026-10-26T02:00:00+00:00", visibility="private"),
            "old": add(5, [GINGER_CAT], "2026-07-01T01:00:00+00:00"),
            "fox only": add(6, [FOX], "2026-10-26T03:00:00+00:00"),
        }
        from eco_common import search
        yield {"ids": ids, "search": search, "query": load_function("query")}


def lost(env, **kwargs):
    kwargs.setdefault("now", NOW)
    names = {v: k for k, v in env["ids"].items()}
    return [names[item["sha256"]] for item, _, _ in env["search"].find_lost_pets(**kwargs)]


def call(env, body):
    event = api_event(body, {"sub": "user-1"})
    event.update(httpMethod="POST", resource="/query/lost-pet")
    response = env["query"].handler(event, None)
    return response["statusCode"], json.loads(response["body"])


@pytest.mark.parametrize("words, expected", [
    ({"species": "cat", "colour": "ginger"}, ["ginger"]),
    ({"species": "cat", "colour": "Orange"}, ["ginger"]),          # owner's word -> detector label
    ({"colour": "black"}, ["black"]),
    ({"species": "cat"}, ["ginger", "black"]),
    ({"species": "dog", "colour": "red"}, ["kelpie"]),              # "red" is a real dog colour too
    ({"breed": "kelpie"}, ["kelpie"]),
    ({"breed": "shorthair", "colour": "ginger"}, ["ginger"]),
    ({"species": "cat", "colour": "white"}, []),
])
def test_lost_pet_by_words_searches_recent_public_sightings(env, words, expected):
    assert lost(env, days=30, **words) == expected


def test_older_sightings_need_a_longer_window(env):
    assert lost(env, species="cat", colour="ginger", days=365) == ["ginger", "old"]


def test_lost_pet_by_photo_returns_the_whole_range_most_alike_first(env):
    photo = {**GINGER_CAT, "embedding": embedding(1, 0.25)}
    matches = env["search"].find_lost_pets(query_pet=photo, now=NOW)
    names = {v: k for k, v in env["ids"].items()}
    # Every public cat in the window, not only the closest: the black cat is shown, ranked last.
    assert [names[item["sha256"]] for item, _, _ in matches] == ["ginger", "black"]
    assert matches[0][2] > 0.9 > matches[1][2]


def test_lost_pet_by_photo_stays_within_the_photos_species(env):
    dog_photo = {**RED_KELPIE, "embedding": embedding(0, 0.1, 1)}
    assert lost(env, query_pet=dog_photo) == ["kelpie"]                # no cat in a dog's results


def test_sightings_without_an_embedding_come_after_those_that_have_one(env):
    from eco_common.files import table
    digest = env["ids"]["black"]
    table().update_item(Key={"PK": f"FILE#{digest}", "SK": "META"}, UpdateExpression="SET animals = :a",
                        ExpressionAttributeValues={":a": [{"species": "cat", "score": Decimal("0.99")}]})
    photo = {**BLACK_CAT, "embedding": embedding(0.2, 1)}               # alike the black cat, whose embedding is gone
    assert lost(env, query_pet=photo) == ["ginger", "black"]


def test_image_score_rescales_the_embedding_and_blends_attributes(env):
    search = env["search"]
    assert search.image_score(GINGER_CAT, GINGER_CAT) == pytest.approx(0.5 + 0.25 * 0.9 + 0.25 * 0.99, abs=1e-3)
    assert search.image_score(GINGER_CAT, {**GINGER_CAT, "embedding": None}) == 0


def test_lost_pet_api(env, monkeypatch):
    monkeypatch.setattr(env["search"], "datetime", type("FrozenClock", (datetime,), {"now": staticmethod(lambda tz=None: NOW)}))
    status, body = call(env, {"species": "cat", "colour": "ginger"})
    assert status == 200 and body["count"] == 1
    [match] = body["matches"]
    assert match["pet"] == {"species": "cat", "colour": "ginger", "breed": "domestic shorthair", "bbox": [0.1, 0.1, 0.4, 0.4]}
    assert match["file"]["sha256"] == env["ids"]["ginger"] and "embedding" not in json.dumps(body)


@pytest.mark.parametrize("body", [{}, {"days": 0}, {"species": "cat", "days": 400}, {"colour": 3},
                                  {"pet": {"species": "cat"}}, {"breed": "x" * 60}])
def test_lost_pet_api_rejects_bad_requests(env, body):
    assert call(env, body)[0] == 400


def test_day_range_is_in_the_users_time_zone(env):
    # 26 Oct in Melbourne (AEDT, UTC+11) is 25 Oct 13:00 UTC to 26 Oct 13:00 UTC.
    assert env["search"].day_range(date(2026, 10, 26), date(2026, 10, 26)) == \
        ("2026-10-25T13:00:00+00:00", "2026-10-26T13:00:00+00:00")


def test_sightings_filters_by_tags_and_time(env):
    items = env["search"].sightings({"fox": 1}, "2026-10-26T00:00:00+00:00", "2026-10-26T02:00:00+00:00")
    assert [i["sha256"] for i in items] == [env["ids"]["ginger"]]
