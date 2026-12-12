"""File records, the tag index and media URLs (see docs/DATA_MODEL.md).

Tags are stored twice: as a map on the file item ({"fox": 2}) and as one index item per
tag (PK "TAG#fox", SK "0002#<sha256>") so that "at least n foxes" is a key range query.
write_tags() changes both in one DynamoDB transaction, guarded by a version number.
"""
import os
import re
import urllib.parse

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

MAX_COUNT = 9999
TAG_RE = re.compile(r"^[a-z][a-z0-9 '\-]{0,49}$")
MEDIA_PATH_RE = re.compile(r"^(images|videos)/([0-9a-f]{64})\.[a-z0-9]+$")
THUMBNAIL_PATH_RE = re.compile(r"^thumbnails/([0-9a-f]{64})\.jpg$")
# A signed link is a bearer link: whoever holds it can open the object until it expires. Links shown
# in galleries last 10 minutes; "Open original" asks for a fresh 60-second link at click time.
SIGNED_URL_SECONDS = 600
OPEN_URL_SECONDS = 60
INVALID_TTL_SECONDS = 24 * 3600


class ConcurrentUpdate(Exception):
    """The file's tags changed between reading and writing them."""


def table():
    return boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])


def file_key(sha256):
    return {"PK": f"FILE#{sha256}", "SK": "META"}


# ------------------------------------------------------------------ tags
def normalise_tag(name):
    """"  Feral   Pig " -> "feral pig"; None if it is not a plausible tag name."""
    tag = " ".join(str(name).split()).lower()
    return tag if TAG_RE.match(tag) else None


def parse_tag_counts(query):
    """Validate {"fox": 2, "cane toad": 1} -> {"fox": 2, "cane toad": 1}; raise ValueError.

    A list of species (["cat"], the {"cat"} style) means at least one of each.
    """
    if isinstance(query, list) and query and all(isinstance(name, str) for name in query):
        query = dict.fromkeys(query, 1)
    if not isinstance(query, dict) or not query:
        raise ValueError('The query must be a JSON object such as {"fox": 2} or a list such as ["cat"].')
    result = {}
    for name, count in query.items():
        tag = normalise_tag(name)
        if tag is None:
            raise ValueError(f"Invalid tag name: {name!r}.")
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_COUNT:
            raise ValueError(f"The count for {tag!r} must be a whole number from 1 to {MAX_COUNT}.")
        result[tag] = max(result.get(tag, 0), count)
    return result


def parse_tag_items(items):
    """Validate ["fox", "cane toad,3"] -> [("fox", None), ("cane toad", 3)]; raise ValueError."""
    if not isinstance(items, list) or not items:
        raise ValueError('"tags" must be a non-empty list such as ["fox,2", "rabbit"].')
    parsed = []
    for item in items:
        name, _, count_text = str(item).partition(",")
        tag = normalise_tag(name)
        if tag is None:
            raise ValueError(f"Invalid tag: {item!r}.")
        count = None
        if count_text.strip():
            if not count_text.strip().isdigit() or not 1 <= int(count_text) <= MAX_COUNT:
                raise ValueError(f"Invalid count in {item!r}.")
            count = int(count_text)
        parsed.append((tag, count))
    return parsed


def index_item(tag, count, sha256, file_type):
    return {"PK": f"TAG#{tag}", "SK": f"{count:04d}#{sha256}", "sha256": sha256, "count": count,
            "fileType": file_type}


def write_tags(item, new_tags, set_fields=None, remove_fields=()):
    """Replace a file's tags and its index items atomically.

    `item` is the file item as read; raises ConcurrentUpdate if someone else changed
    the tags since then, so the caller can re-read and retry. `set_fields` and
    `remove_fields` change other attributes of the file item in the same transaction.
    """
    sha256 = item["sha256"]
    old_tags = {k: int(v) for k, v in (item.get("tags") or {}).items()}
    new_tags = {k: int(v) for k, v in new_tags.items() if int(v) > 0}
    version = int(item.get("tagVersion", 0))
    name = os.environ["TABLE_NAME"]

    names, values = {}, {":tags": new_tags, ":next": version + 1, ":v": version}
    sets = ["tags = :tags", "tagVersion = :next"]
    for n, (field, value) in enumerate((set_fields or {}).items()):
        names[f"#s{n}"], values[f":s{n}"] = field, value
        sets.append(f"#s{n} = :s{n}")
    expression = "SET " + ", ".join(sets)
    if remove_fields:
        for n, field in enumerate(remove_fields):
            names[f"#r{n}"] = field
        expression += " REMOVE " + ", ".join(f"#r{n}" for n in range(len(remove_fields)))
    update = {
        "TableName": name,
        "Key": file_key(sha256),
        "UpdateExpression": expression,
        "ConditionExpression": "attribute_exists(PK) AND (attribute_not_exists(tagVersion) OR tagVersion = :v)",
        "ExpressionAttributeValues": values,
    }
    if names:
        update["ExpressionAttributeNames"] = names
    actions = [{"Update": update}]
    for tag, count in old_tags.items():
        if new_tags.get(tag) != count:
            actions.append({"Delete": {"TableName": name, "Key": {"PK": f"TAG#{tag}", "SK": f"{count:04d}#{sha256}"}}})
    for tag, count in new_tags.items():
        if old_tags.get(tag) != count:
            actions.append({"Put": {"TableName": name,
                                    "Item": index_item(tag, count, sha256, item.get("fileType", "image"))}})
    try:
        # The resource's client accepts plain Python values, like Table methods do.
        boto3.resource("dynamodb").meta.client.transact_write_items(TransactItems=actions)
    except ClientError as err:
        if err.response["Error"]["Code"] == "TransactionCanceledException":
            raise ConcurrentUpdate(sha256) from err
        raise
    return new_tags


def files_with_tags(tag_counts):
    """sha256 of every file that has at least the given count of every tag (logical AND)."""
    matches = None
    for tag, minimum in tag_counts.items():
        shas, kwargs = set(), {
            "KeyConditionExpression": Key("PK").eq(f"TAG#{tag}") & Key("SK").gte(f"{minimum:04d}#"),
            "ProjectionExpression": "sha256",
        }
        while True:
            page = table().query(**kwargs)
            shas.update(i["sha256"] for i in page["Items"])
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        matches = shas if matches is None else matches & shas
        if not matches:
            return set()
    return matches or set()


def get_files(shas):
    """Batch-read file items (100 keys per request, retrying unprocessed keys)."""
    shas, items = list(shas), []
    resource = boto3.resource("dynamodb")
    name = os.environ["TABLE_NAME"]
    for start in range(0, len(shas), 100):
        request = {name: {"Keys": [file_key(s) for s in shas[start:start + 100]]}}
        while request:
            response = resource.batch_get_item(RequestItems=request)
            items.extend(response["Responses"].get(name, []))
            request = response.get("UnprocessedKeys") or None
    return items


# ------------------------------------------------------------------ access control
def can_view_file(item, viewer_sub):
    """Public media is visible to signed-in users; private media only to its owner.

    A missing/unknown visibility value is treated as private (fail closed for old
    records). Never generate a signed S3 URL before applying this check.
    """
    return item.get("visibility") == "public" or bool(
        viewer_sub and item.get("ownerSub") and item["ownerSub"] == viewer_sub
    )


# ------------------------------------------------------------------ URLs
def object_key_from_url(url):
    """Accept the canonical URL, a presigned URL or a bare key; return the object key or None."""
    bucket = os.environ["MEDIA_BUCKET"]
    parsed = urllib.parse.urlparse(str(url).strip())
    if not parsed.scheme:
        return urllib.parse.unquote(parsed.path).lstrip("/") or None
    if parsed.scheme != "https":
        return None
    host, path = parsed.netloc.lower(), urllib.parse.unquote(parsed.path).lstrip("/")
    if host.startswith(f"{bucket}.s3.") and host.endswith(".amazonaws.com"):
        return path or None
    if host.startswith("s3.") and host.endswith(".amazonaws.com") and path.startswith(f"{bucket}/"):
        return path[len(bucket) + 1:] or None   # path-style URL
    return None


def sha_from_media_url(url):
    """sha256 of the file that an original or thumbnail URL points at, or None."""
    key = object_key_from_url(url)
    if not key:
        return None
    match = MEDIA_PATH_RE.match(key) or THUMBNAIL_PATH_RE.match(key)
    return match.groups()[-1] if match else None


def signed_url(s3, key, seconds=None):
    return s3.generate_presigned_url("get_object", Params={"Bucket": os.environ["MEDIA_BUCKET"], "Key": key},
                                     ExpiresIn=seconds or SIGNED_URL_SECONDS)


def mark_invalid(sha256, reason, now=None):
    """Record that an uploaded file is not usable media, so it is never listed or tagged.

    The record stays for a day (TTL) so the uploader can see why. Returns False when there is
    nothing to mark: no such record, already invalid, or tags exist (the file was readable after all).
    """
    import time
    try:
        table().update_item(
            Key=file_key(sha256),
            UpdateExpression=("SET #status = :invalid, invalidReason = :reason, expiresAt = :ttl "
                              "REMOVE GSI1PK, GSI1SK, animals, thumbnailKey, thumbnailUrl"),
            ConditionExpression=("attribute_exists(PK) AND #status <> :invalid "
                                 "AND (attribute_not_exists(tags) OR size(tags) = :zero)"),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":invalid": "INVALID", ":reason": reason, ":zero": 0,
                                       ":ttl": int(now if now is not None else time.time()) + INVALID_TTL_SECONDS},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return False
    return True


def reject_media(sha256, reason):
    """Mark an unusable upload INVALID; True when the record is INVALID afterwards.

    Two functions can find the same bad file at once (the thumbnail and the tagger both read every
    image), and only one of them wins mark_invalid. Each caller deletes the stored objects whenever
    this returns True, so the objects go whichever function got there first.
    """
    if mark_invalid(sha256, reason):
        return True
    item = table().get_item(Key=file_key(sha256), ConsistentRead=True).get("Item") or {}
    return item.get("status") == "INVALID"


def describe_file(s3, item):
    """Public view of a file item, with links that work for an hour (the bucket is private)."""
    result = {
        "sha256": item["sha256"],
        "fileType": item.get("fileType"),
        "fileUrl": item.get("fileUrl"),
        "thumbnailUrl": item.get("thumbnailUrl"),
        "tags": {k: int(v) for k, v in (item.get("tags") or {}).items()},
        "createdAt": item.get("createdAt"),
        "fileSignedUrl": signed_url(s3, item["s3Key"]) if item.get("s3Key") else None,
        "thumbnailSignedUrl": signed_url(s3, item["thumbnailKey"]) if item.get("thumbnailKey") else None,
    }
    # Tag queries return thumbnails for images and the video itself for videos.
    result["previewUrl"] = result["fileSignedUrl"] if result["fileType"] == "video" else result["thumbnailSignedUrl"]
    return result
