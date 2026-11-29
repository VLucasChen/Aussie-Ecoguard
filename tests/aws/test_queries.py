import json

import boto3
import pytest
from moto import mock_aws

from aws_helpers import api_event, load_function

BUCKET = "media"
OWNER = {"sub": "owner-1", "email_verified": "true"}
OTHER = {"sub": "someone-else", "email_verified": "true"}


def sha(n):
    return f"{n:064x}"


def url(key):
    return f"https://{BUCKET}.s3.ap-southeast-2.amazonaws.com/{key}"


@pytest.fixture
def env(monkeypatch):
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
        monkeypatch.setenv("MEDIA_BUCKET", BUCKET)
        from eco_common import files

        def add_file(n, tags, file_type="image", owner="owner-1"):
            digest = sha(n)
            key = f"{'images' if file_type == 'image' else 'videos'}/{digest}.{'jpg' if file_type == 'image' else 'mp4'}"
            item = {"PK": f"FILE#{digest}", "SK": "META", "sha256": digest, "status": "READY",
                    "fileType": file_type, "s3Key": key, "fileUrl": url(key), "ownerSub": owner,
                    "thumbnailKey": f"thumbnails/{digest}.jpg", "thumbnailUrl": url(f"thumbnails/{digest}.jpg"),
                    "visibility": "public", "createdAt": f"2026-10-{n:02d}T00:00:00+00:00"}
            if file_type == "video":
                item["frameKeys"] = [f"frames/{digest}/0000.jpg"]
            table.put_item(Item=item)
            for k in [key, item["thumbnailKey"]] + item.get("frameKeys", []):
                s3.put_object(Bucket=BUCKET, Key=k, Body=b"x")
            files.write_tags(item, tags)
            return digest

        ids = {
            "a": add_file(1, {"fox": 2, "rabbit": 1}),
            "b": add_file(2, {"fox": 1}),
            "c": add_file(3, {"fox": 3, "cane toad": 3}, file_type="video"),
            "d": add_file(4, {"feral pig": 1, "cane toad": 3}),
        }
        yield {"s3": s3, "table": table, "ids": ids, "query": load_function("query"),
               "tag_edit": load_function("tag_edit"), "delete": load_function("delete")}


def call(module, method, resource, body=None, query=None, claims=OWNER):
    event = api_event(body if body is not None else "", claims)
    event.update(httpMethod=method, resource=resource)
    if query:
        event["queryStringParameters"] = {k: v[-1] for k, v in query.items()}
        event["multiValueQueryStringParameters"] = query
    response = module.handler(event, None)
    return response["statusCode"], json.loads(response["body"])


def found(body):
    return {f["sha256"] for f in body["files"]}


# ------------------------------------------------------------------ 2.2.1 tags and counts
@pytest.mark.parametrize("query, expected", [
    ({"fox": 2}, {"a", "c"}),
    ({"Fox": 1}, {"a", "b", "c"}),
    ({"feral pig": 1, "cane toad": 3}, {"d"}),     # logical AND
    ({"fox": 2, "rabbit": 1}, {"a"}),
    ({"fox": 4}, set()),
    ({"kangaroo": 1}, set()),
])
def test_query_by_tag_counts(env, query, expected):
    status, body = call(env["query"], "POST", "/query/tags", query)
    assert status == 200
    assert found(body) == {env["ids"][k] for k in expected}


@pytest.mark.parametrize("query", [{}, {"fox": 0}, {"fox": "two"}, {"fox": True}, [], [1], [""], {"": 1}])
def test_invalid_tag_queries(env, query):
    assert call(env["query"], "POST", "/query/tags", query)[0] == 400


def test_a_species_list_means_at_least_one_of_each(env):
    # The spec's {"cat"} style: species without counts.
    status, body = call(env["query"], "POST", "/query/tags", ["Cane Toad", "fox"])
    assert status == 200 and found(body) == {env["ids"]["c"]}
    assert body["query"] == {"cane toad": 1, "fox": 1}


def test_results_link_thumbnails_for_images_and_the_video_itself(env):
    _, body = call(env["query"], "POST", "/query/tags", {"fox": 2})
    by_id = {f["sha256"]: f for f in body["files"]}
    image, video = by_id[env["ids"]["a"]], by_id[env["ids"]["c"]]
    assert image["previewUrl"] == image["thumbnailSignedUrl"]
    assert "/thumbnails/" in image["previewUrl"] and "X-Amz-Signature" in image["previewUrl"]
    assert video["previewUrl"] == video["fileSignedUrl"]
    assert "/videos/" in video["previewUrl"]
    assert [f["sha256"] for f in body["files"]] == [env["ids"]["c"], env["ids"]["a"]]   # newest first


def test_query_by_species(env):
    status, body = call(env["query"], "GET", "/query/species", query={"name": ["cane toad"]})
    assert status == 200 and found(body) == {env["ids"]["c"], env["ids"]["d"]}
    _, body = call(env["query"], "GET", "/query/species", query={"name": ["fox,cane toad"]})
    assert found(body) == {env["ids"]["c"]}
    assert call(env["query"], "GET", "/query/species")[0] == 400


# ------------------------------------------------------------------ 2.2.2 thumbnail -> full
def test_thumbnail_url_resolves_to_full_size_file(env):
    a = env["ids"]["a"]
    status, body = call(env["query"], "GET", "/query/thumbnail", query={"url": [url(f"thumbnails/{a}.jpg")]})
    assert status == 200
    assert body["fileUrl"] == url(f"images/{a}.jpg")
    assert "X-Amz-Signature" in body["fileSignedUrl"]


def test_presigned_thumbnail_url_also_works(env):
    c = env["ids"]["c"]
    signed = url(f"thumbnails/{c}.jpg") + "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=abc"
    status, body = call(env["query"], "GET", "/query/thumbnail", query={"url": [signed]})
    assert status == 200 and body["fileUrl"] == url(f"videos/{c}.mp4") and body["fileType"] == "video"


@pytest.mark.parametrize("bad, status", [
    (url("images/" + "0" * 64 + ".jpg"), 400),            # not a thumbnail
    ("https://evil.example.com/thumbnails/" + "0" * 63 + "1.jpg", 400),
    (url("thumbnails/" + "f" * 64 + ".jpg"), 404),        # no such file
])
def test_bad_thumbnail_urls(env, bad, status):
    assert call(env["query"], "GET", "/query/thumbnail", query={"url": [bad]})[0] == status


# ------------------------------------------------------------------ 2.3.1 bulk tag edit
def test_bulk_add_updates_tags_and_index(env):
    a, b = env["ids"]["a"], env["ids"]["b"]
    status, body = call(env["tag_edit"], "POST", "/tags",
                        {"url": [url(f"images/{a}.jpg"), url(f"thumbnails/{b}.jpg")], "tags": ["rabbit,2"], "operation": 1})
    assert status == 200
    assert [u["tags"] for u in body["updated"]] == [{"fox": 2, "rabbit": 3}, {"fox": 1, "rabbit": 2}]
    _, result = call(env["query"], "POST", "/query/tags", {"rabbit": 2})
    assert found(result) == {a, b}


def test_bulk_remove_ignores_tags_the_file_does_not_have(env):
    a, c = env["ids"]["a"], env["ids"]["c"]
    status, body = call(env["tag_edit"], "POST", "/tags",
                        {"url": [url(f"images/{a}.jpg"), url(f"videos/{c}.mp4")], "tags": ["fox,1", "kangaroo"],
                         "operation": 0})
    assert status == 200
    assert [u["tags"] for u in body["updated"]] == [{"fox": 1, "rabbit": 1}, {"fox": 2, "cane toad": 3}]
    _, result = call(env["query"], "POST", "/query/tags", {"fox": 2})
    assert found(result) == {c}


def test_removing_a_tag_without_count_removes_it(env):
    a = env["ids"]["a"]
    _, body = call(env["tag_edit"], "POST", "/tags", {"url": [url(f"images/{a}.jpg")], "tags": ["fox"], "operation": 0})
    assert body["updated"][0]["tags"] == {"rabbit": 1}
    _, result = call(env["query"], "GET", "/query/species", query={"name": ["fox"]})
    assert a not in found(result)


def test_only_the_uploader_can_edit_and_unknown_urls_are_reported(env):
    a = env["ids"]["a"]
    _, body = call(env["tag_edit"], "POST", "/tags",
                   {"url": [url(f"images/{a}.jpg"), url("images/" + "e" * 64 + ".jpg"), "not a url"],
                    "tags": ["fox"], "operation": 1}, claims=OTHER)
    assert body["forbidden"] == [url(f"images/{a}.jpg")]
    assert body["notFound"] == [url("images/" + "e" * 64 + ".jpg")]
    assert body["invalid"] == ["not a url"]


@pytest.mark.parametrize("body", [
    {"url": ["x"], "tags": ["fox"], "operation": 2},
    {"url": ["x"], "tags": ["fox"], "operation": True},
    {"url": [], "tags": ["fox"], "operation": 1},
    {"url": ["x"], "tags": [], "operation": 1},
    {"url": ["x"], "tags": ["fox,zero"], "operation": 1},
])
def test_invalid_tag_edits(env, body):
    assert call(env["tag_edit"], "POST", "/tags", body)[0] == 400


# ------------------------------------------------------------------ 2.3.2 delete
def test_delete_removes_objects_and_every_db_entry(env):
    c = env["ids"]["c"]
    status, body = call(env["delete"], "POST", "/files/delete", {"urls": [url(f"videos/{c}.mp4")]})
    assert status == 200
    assert body["deleted"][0]["objects"] == sorted([f"videos/{c}.mp4", f"thumbnails/{c}.jpg", f"frames/{c}/0000.jpg"])
    assert env["s3"].list_objects_v2(Bucket=BUCKET, Prefix=f"frames/{c}/").get("KeyCount") == 0
    remaining = [i for i in env["table"].scan()["Items"] if c in (i.get("sha256"), i["PK"][5:])]
    assert remaining == []
    _, result = call(env["query"], "POST", "/query/tags", {"cane toad": 1})
    assert found(result) == {env["ids"]["d"]}


def test_delete_reports_other_owners_and_missing_files(env):
    a = env["ids"]["a"]
    _, body = call(env["delete"], "POST", "/files/delete",
                   {"urls": [url(f"images/{a}.jpg"), url("images/" + "e" * 64 + ".jpg")]}, claims=OTHER)
    assert body["forbidden"] == [url(f"images/{a}.jpg")] and body["deleted"] == []
    assert body["notFound"] == [url("images/" + "e" * 64 + ".jpg")]
    env["s3"].head_object(Bucket=BUCKET, Key=f"images/{a}.jpg")   # still there


def test_delete_requires_a_list(env):
    assert call(env["delete"], "POST", "/files/delete", {"urls": "x"})[0] == 400


def test_stale_tag_write_is_rejected(env):
    from eco_common import files
    a = env["ids"]["a"]
    stale = env["table"].get_item(Key={"PK": f"FILE#{a}", "SK": "META"})["Item"]
    files.write_tags(stale, {"fox": 5})
    with pytest.raises(files.ConcurrentUpdate):
        files.write_tags(stale, {"fox": 9})   # based on the old version
    assert env["table"].get_item(Key={"PK": f"FILE#{a}", "SK": "META"})["Item"]["tags"] == {"fox": 5}


# ------------------------------------------------------------------ security: private media isolation
def test_private_tag_results_visible_only_to_owner(env):
    digest = env["ids"]["a"]
    env["table"].update_item(Key={"PK": f"FILE#{digest}", "SK": "META"},
                             UpdateExpression="SET visibility = :private",
                             ExpressionAttributeValues={":private": "private"})
    _, mine = call(env["query"], "POST", "/query/tags", {"fox": 2}, claims=OWNER)
    _, theirs = call(env["query"], "POST", "/query/tags", {"fox": 2}, claims=OTHER)
    assert digest in found(mine)
    assert digest not in found(theirs)
    assert all("X-Amz-Signature" in f["fileSignedUrl"] for f in mine["files"])
    assert all(f["sha256"] != digest for f in theirs["files"])


def test_private_species_and_thumbnail_lookup_do_not_leak_signed_urls(env):
    digest = env["ids"]["a"]
    env["table"].update_item(Key={"PK": f"FILE#{digest}", "SK": "META"},
                             UpdateExpression="SET visibility = :private",
                             ExpressionAttributeValues={":private": "private"})
    _, private_species = call(env["query"], "GET", "/query/species", query={"name": ["rabbit"]}, claims=OTHER)
    assert private_species["count"] == 0 and private_species["files"] == []
    thumbnail = url(f"thumbnails/{digest}.jpg")
    status, response = call(env["query"], "GET", "/query/thumbnail", query={"url": [thumbnail]}, claims=OTHER)
    assert status == 404 and "fileSignedUrl" not in response
    status, response = call(env["query"], "GET", "/query/thumbnail", query={"url": [thumbnail]}, claims=OWNER)
    assert status == 200 and "X-Amz-Signature" in response["fileSignedUrl"]


def test_legacy_missing_visibility_is_private_by_default(env):
    digest = env["ids"]["b"]
    env["table"].update_item(Key={"PK": f"FILE#{digest}", "SK": "META"},
                             UpdateExpression="REMOVE visibility")
    _, mine = call(env["query"], "POST", "/query/tags", {"fox": 1}, claims=OWNER)
    _, theirs = call(env["query"], "POST", "/query/tags", {"fox": 1}, claims=OTHER)
    assert digest in found(mine)
    assert digest not in found(theirs)


def test_public_files_remain_visible_to_other_users(env):
    _, response = call(env["query"], "POST", "/query/tags", {"fox": 2}, claims=OTHER)
    assert response["count"] == 2
    assert all(f["previewUrl"] and "X-Amz-Signature" in f["previewUrl"] for f in response["files"])


def test_query_requires_authenticated_identity(env):
    event = api_event({"fox": 1})
    event.update(httpMethod="POST", resource="/query/tags")
    response = env["query"].handler(event, None)
    assert response["statusCode"] == 401
    assert "files" not in json.loads(response["body"])


# ------------------------------------------------------------------ short-lived links
def link(env, n, kind="file", claims=OWNER, sha_value=None):
    return call(env["query"], "GET", "/query/link", query={"sha": [sha_value or sha(n)], "kind": [kind]}, claims=claims)


def test_open_link_is_fresh_and_lasts_a_minute(env):
    status, body = link(env, 1)
    assert status == 200 and body["expiresIn"] == 60 and body["fileType"] == "image"
    assert "X-Amz-Expires=60" in body["url"] and f"images/{sha(1)}.jpg" in body["url"]
    assert link(env, 1, "thumbnail")[1]["url"].count(f"thumbnails/{sha(1)}.jpg") == 1


def test_gallery_links_last_minutes_not_an_hour(env):
    status, body = call(env["query"], "POST", "/query/tags", {"fox": 1})
    assert status == 200
    for item in body["files"]:
        assert "X-Amz-Expires=600" in item["fileSignedUrl"] and "X-Amz-Expires=600" in item["thumbnailSignedUrl"]


def test_private_files_get_no_link_for_other_users(env):
    env["table"].update_item(Key={"PK": f"FILE#{sha(2)}", "SK": "META"}, UpdateExpression="SET visibility = :p",
                             ExpressionAttributeValues={":p": "private"})
    assert link(env, 2, claims=OWNER)[0] == 200
    assert link(env, 2, claims=OTHER) == (404, {"message": "No such file."})
    assert link(env, 1, claims=OTHER)[0] == 200                       # public files are open to signed-in users


@pytest.mark.parametrize("kind, sha_value", [("file", "abc"), ("original", None), ("file", "0" * 64)])
def test_open_link_rejects_bad_requests(env, kind, sha_value):
    status, _ = link(env, 1, kind, sha_value=sha_value)
    assert status in (400, 404)
