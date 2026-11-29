"""POST /files/delete: delete files, their thumbnails and video frames, and every DB entry.

{"urls": ["<file or thumbnail URL>", ...]}

The file item and its tag index items are removed in one DynamoDB transaction, so a
file never half-disappears from queries; the S3 objects are deleted afterwards.
Only the uploader of a file may delete it.
"""
import os

import boto3
from botocore.exceptions import ClientError

from eco_common.files import file_key, sha_from_media_url, table
from eco_common.http import json_response, parse_json_body, user_claims

s3 = boto3.client("s3")
MAX_URLS = 100


def object_keys(item, sha256):
    keys = [k for k in (item.get("s3Key"), item.get("thumbnailKey")) if k]
    keys += list(item.get("frameKeys") or [])
    # Also catch frames written by a run that never reached the database.
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=os.environ["MEDIA_BUCKET"], Prefix=f"frames/{sha256}/"):
        keys += [o["Key"] for o in page.get("Contents", [])]
    return sorted(set(keys))


def delete_records(item, sha256):
    name = os.environ["TABLE_NAME"]
    actions = [{"Delete": {"TableName": name, "Key": file_key(sha256), "ConditionExpression": "attribute_exists(PK)"}}]
    for tag, count in (item.get("tags") or {}).items():
        actions.append({"Delete": {"TableName": name, "Key": {"PK": f"TAG#{tag}", "SK": f"{int(count):04d}#{sha256}"}}})
    boto3.resource("dynamodb").meta.client.transact_write_items(TransactItems=actions)


def delete_objects(keys):
    for start in range(0, len(keys), 1000):
        s3.delete_objects(Bucket=os.environ["MEDIA_BUCKET"],
                          Delete={"Objects": [{"Key": k} for k in keys[start:start + 1000]], "Quiet": True})


def handler(event, context):
    body = parse_json_body(event)
    urls = (body or {}).get("urls", (body or {}).get("url"))
    if not isinstance(urls, list) or not urls or len(urls) > MAX_URLS:
        return json_response(400, {"message": f'"urls" must be a list of 1 to {MAX_URLS} file URLs.'})

    user_sub = user_claims(event).get("sub")
    results = {"deleted": [], "notFound": [], "forbidden": [], "invalid": []}
    for url in urls:
        sha256 = sha_from_media_url(url)
        if sha256 is None:
            results["invalid"].append(url)
            continue
        item = table().get_item(Key=file_key(sha256), ConsistentRead=True).get("Item")
        if not item:
            results["notFound"].append(url)
            continue
        if item.get("ownerSub") != user_sub:
            results["forbidden"].append(url)
            continue
        keys = object_keys(item, sha256)
        try:
            delete_records(item, sha256)
        except ClientError as err:
            if err.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            results["notFound"].append(url)   # deleted by a parallel request
            continue
        delete_objects(keys)
        results["deleted"].append({"url": url, "objects": keys})
    return json_response(200, results)
