"""DynamoDB Streams (file items) -> SNS e-mail alerts per species (spec 4.4).

A file triggers an alert when a species appears on it or its count changes, whether
the tags came from the tagger (new upload) or from a manual edit (update). The message
carries the changed species as an SNS attribute, so each subscriber's filter policy
decides who receives it: someone watching "fox" never hears about cats.
"""
import json
import logging
import os

import boto3
from boto3.dynamodb.types import TypeDeserializer
from botocore.config import Config

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sns = boto3.client("sns")
s3 = boto3.client("s3", config=Config(signature_version="s3v4"))
deserializer = TypeDeserializer()

LINK_SECONDS = 3600


def to_python(image):
    return {key: deserializer.deserialize(value) for key, value in (image or {}).items()}


def changed_species(old_tags, new_tags):
    """Species present after the change whose count is new or different."""
    old = {k: int(v) for k, v in (old_tags or {}).items()}
    return sorted(tag for tag, count in (new_tags or {}).items() if int(count) > 0 and old.get(tag) != int(count))


def preview_link(item):
    key = item.get("s3Key") if item.get("fileType") == "video" else item.get("thumbnailKey")
    if not key:
        return None
    return s3.generate_presigned_url("get_object", Params={"Bucket": os.environ["MEDIA_BUCKET"], "Key": key},
                                     ExpiresIn=LINK_SECONDS)


def build_message(item, species, is_new):
    tags = {k: int(v) for k, v in (item.get("tags") or {}).items()}
    names = ", ".join(species)
    subject = f"Aussie EcoGuard: {names} {'spotted' if is_new else 'updated'}"
    lines = [
        f"{'A new' if is_new else 'An updated'} {item.get('fileType', 'file')} matches your alert for: {names}.",
        "",
        "Detected in this file:",
        *[f"  - {tag}: {count}" for tag, count in sorted(tags.items())],
        "",
        f"File: {item.get('fileUrl')}",
    ]
    link = preview_link(item)
    if link:
        lines.append(f"Preview (valid for 1 hour): {link}")
    if os.environ.get("APP_URL"):
        lines.append(f"Open Aussie EcoGuard: {os.environ['APP_URL']}")
    lines += ["", "You receive this because you subscribed to these species in Aussie EcoGuard."]
    return subject[:100], "\n".join(lines)


def handler(event, context):
    published = 0
    for record in event.get("Records", []):
        if record.get("eventName") not in ("INSERT", "MODIFY"):
            continue
        new = to_python(record["dynamodb"].get("NewImage"))
        old = to_python(record["dynamodb"].get("OldImage"))
        if new.get("SK") != "META" or not str(new.get("PK", "")).startswith("FILE#"):
            continue
        # Never broadcast private files to subscribers. SNS deliveries include
        # signed S3 URLs, so checking ownership only in the REST API is insufficient.
        # Unknown/legacy visibility also fails closed.
        if new.get("visibility") != "public":
            continue
        species = changed_species(old.get("tags"), new.get("tags"))
        if not species:
            continue
        subject, body = build_message(new, species, is_new=not old.get("tags"))
        sns.publish(
            TopicArn=os.environ["TOPIC_ARN"],
            Subject=subject,
            Message=body,
            MessageAttributes={
                "species": {"DataType": "String.Array", "StringValue": json.dumps(species)},
                "fileType": {"DataType": "String", "StringValue": str(new.get("fileType", "unknown"))},
            },
        )
        published += 1
        logger.info("Alert for %s: %s", new.get("sha256"), species)
    return {"published": published}
