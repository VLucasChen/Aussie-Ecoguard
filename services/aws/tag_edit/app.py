"""POST /tags: add or remove tags on many files at once (spec 4.3).

{"url": ["<file URL>", ...], "tags": ["fox,2", "rabbit"], "operation": 1}

* operation 1 adds: "fox,2" adds two foxes, "rabbit" adds one.
* operation 0 removes: "fox,2" removes two foxes, "rabbit" removes the tag; tags the
  file does not have are ignored.

Only the uploader of a file may change its tags. Each file is updated in one
transaction (tags map + tag index), retried if another edit got there first.
"""
from eco_common.files import (ConcurrentUpdate, file_key, parse_tag_items, sha_from_media_url, table,
                              write_tags)
from eco_common.http import json_response, parse_json_body, user_claims

MAX_URLS = 100
MAX_ATTEMPTS = 3


def apply(tags, changes, operation):
    tags = dict(tags)
    for tag, count in changes:
        if operation == 1:
            tags[tag] = min(tags.get(tag, 0) + (count or 1), 9999)
        elif tag in tags:
            tags[tag] = 0 if count is None else tags[tag] - count
            if tags[tag] <= 0:
                del tags[tag]
    return tags


def edit_file(sha256, changes, operation, user_sub):
    for _ in range(MAX_ATTEMPTS):
        item = table().get_item(Key=file_key(sha256), ConsistentRead=True).get("Item")
        if not item:
            return "notFound", None
        if item.get("ownerSub") != user_sub:
            return "forbidden", None
        new_tags = apply({k: int(v) for k, v in (item.get("tags") or {}).items()}, changes, operation)
        try:
            return "updated", write_tags(item, new_tags)
        except ConcurrentUpdate:
            continue
    return "conflict", None


def handler(event, context):
    body = parse_json_body(event)
    if body is None:
        return json_response(400, {"message": "Request body must be a JSON object."})
    urls = body.get("url", body.get("urls"))
    operation = body.get("operation")
    if not isinstance(urls, list) or not urls or len(urls) > MAX_URLS:
        return json_response(400, {"message": f'"url" must be a list of 1 to {MAX_URLS} file URLs.'})
    if operation not in (0, 1) or isinstance(operation, bool):
        return json_response(400, {"message": '"operation" must be 1 (add) or 0 (remove).'})
    try:
        changes = parse_tag_items(body.get("tags"))
    except ValueError as err:
        return json_response(400, {"message": str(err)})

    user_sub = user_claims(event).get("sub")
    results = {"updated": [], "notFound": [], "forbidden": [], "invalid": [], "conflict": []}
    for url in urls:
        sha256 = sha_from_media_url(url)
        if sha256 is None:
            results["invalid"].append(url)
            continue
        outcome, tags = edit_file(sha256, changes, operation, user_sub)
        results[outcome].append({"url": url, "tags": tags} if outcome == "updated" else url)
    return json_response(200, results)
