"""Read-only queries (spec 4.3):

POST /query/tags        {"fox": 2, "cane toad": 1}  files with >= 2 foxes AND >= 1 cane toad
                        ["cat"]                     files with at least one cat
GET  /query/species     ?name=cat (repeat or comma-separate for several species, AND)
GET  /query/thumbnail   ?url=<thumbnail URL>  -> the full-size file
GET  /query/link        ?sha=<sha256>&kind=file|thumbnail  -> a fresh 60-second link, after the access check
POST /query/lost-pet    {"species": "cat", "colour": "ginger", "breed": "...", "days": 30}
                        or {"pet": <detector description of the owner's photo>} (sent by the
                        Google Cloud search service); recent public sightings, best first
"""
import re

import boto3
from botocore.config import Config

from eco_common.files import (OPEN_URL_SECONDS, THUMBNAIL_PATH_RE, can_view_file, describe_file, file_key,
                              files_with_tags, get_files, normalise_tag, object_key_from_url,
                              parse_tag_counts, signed_url, table)
from eco_common.http import json_response, parse_json_body, user_claims
from eco_common.search import DEFAULT_DAYS, MAX_DAYS, find_lost_pets, public_pet

s3 = boto3.client("s3", config=Config(signature_version="s3v4"))


def matching_files(tag_counts, viewer_sub=None):
    items = get_files(files_with_tags(tag_counts))
    # Authorise BEFORE converting S3 object keys into temporary download links.
    items = [item for item in items if can_view_file(item, viewer_sub)]
    items.sort(key=lambda item: item.get("createdAt", ""), reverse=True)
    return [describe_file(s3, item) for item in items]


def query_tags(event):
    body = parse_json_body(event, allow_list=True)
    try:
        tag_counts = parse_tag_counts(body)
    except ValueError as err:
        return json_response(400, {"message": str(err)})
    files = matching_files(tag_counts, user_claims(event).get("sub"))
    return json_response(200, {"query": tag_counts, "count": len(files), "files": files})


def query_species(event):
    raw = (event.get("multiValueQueryStringParameters") or {}).get("name") or []
    names = [part for value in raw for part in value.split(",") if part.strip()]
    species = [normalise_tag(name) for name in names]
    if not species or None in species:
        return json_response(400, {"message": "Give one or more valid species, e.g. ?name=cat."})
    files = matching_files({name: 1 for name in species}, user_claims(event).get("sub"))
    return json_response(200, {"species": sorted(set(species)), "count": len(files), "files": files})


def query_thumbnail(event):
    url = (event.get("queryStringParameters") or {}).get("url", "")
    key = object_key_from_url(url) or ""
    match = THUMBNAIL_PATH_RE.match(key)
    if not match:
        return json_response(400, {"message": "url must be a thumbnail URL from this application."})
    item = table().get_item(Key=file_key(match.group(1))).get("Item")
    # Respond identically for unknown and unauthorised files: no ownership oracle.
    if not item or not can_view_file(item, user_claims(event).get("sub")):
        return json_response(404, {"message": "No file has this thumbnail."})
    described = describe_file(s3, item)
    return json_response(200, {"thumbnailUrl": described["thumbnailUrl"], "fileUrl": described["fileUrl"],
                               "fileSignedUrl": described["fileSignedUrl"], "fileType": described["fileType"]})


def query_link(event):
    """A fresh, very short-lived link for one file, minted only after the access check.

    Gallery links last minutes; this one is for "open the original" so a link copied out of the page
    is dead almost at once.
    """
    params = event.get("queryStringParameters") or {}
    sha, kind = str(params.get("sha", "")).lower(), params.get("kind", "file")
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or kind not in ("file", "thumbnail"):
        return json_response(400, {"message": "sha must be a 64-character hash and kind file or thumbnail."})
    item = table().get_item(Key=file_key(sha)).get("Item")
    key = item and (item.get("s3Key") if kind == "file" else item.get("thumbnailKey"))
    # Same answer for unknown, unauthorised and not-yet-processed: no ownership oracle.
    if not item or not key or not can_view_file(item, user_claims(event).get("sub")):
        return json_response(404, {"message": "No such file."})
    return json_response(200, {"url": signed_url(s3, key, OPEN_URL_SECONDS), "expiresIn": OPEN_URL_SECONDS,
                               "fileType": item.get("fileType")})


def lost_pet_matches(matches):
    return [{"score": score, "pet": public_pet(pet), "file": describe_file(s3, item)} for item, pet, score in matches]


def query_lost_pet(event):
    body = parse_json_body(event)
    if body is None:
        return json_response(400, {"message": "Request body must be a JSON object."})
    days = body.get("days", DEFAULT_DAYS)
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        return json_response(400, {"message": f'"days" must be a whole number from 1 to {MAX_DAYS}.'})
    pet = body.get("pet")
    if pet is not None and not (isinstance(pet, dict) and isinstance(pet.get("embedding"), str)):
        return json_response(400, {"message": '"pet" must be the detector\'s description of a pet, with an embedding.'})
    words = {k: body.get(k) for k in ("species", "colour", "breed")}
    if any(v is not None and (not isinstance(v, str) or len(v) > 50) for v in words.values()):
        return json_response(400, {"message": "species, colour and breed must be short strings."})
    species = normalise_tag(words["species"]) if words["species"] else None
    if pet is None and not any(words.values()):
        return json_response(400, {"message": "Describe the pet (species, colour or breed) or send its photo."})
    matches = find_lost_pets(species=species, colour=words["colour"], breed=words["breed"], query_pet=pet, days=days)
    query = {"species": species, "colour": words["colour"], "breed": words["breed"], "days": days,
             "byImage": pet is not None}
    return json_response(200, {"query": query, "count": len(matches), "matches": lost_pet_matches(matches)})


ROUTES = {
    ("POST", "/query/tags"): query_tags,
    ("GET", "/query/species"): query_species,
    ("GET", "/query/thumbnail"): query_thumbnail,
    ("GET", "/query/link"): query_link,
    ("POST", "/query/lost-pet"): query_lost_pet,
}


def handler(event, context):
    # Gateway performs JWT verification; reject requests with missing authorizer
    # claims here too, so configuration mistakes cannot expose signed S3 URLs.
    if not user_claims(event).get("sub"):
        return json_response(401, {"message": "Authentication required."})
    route = ROUTES.get((event.get("httpMethod"), event.get("resource")))
    if route is None:
        return json_response(404, {"message": "Unknown route."})
    return route(event)
