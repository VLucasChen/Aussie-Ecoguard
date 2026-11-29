"""POST /chat: talk to the Lex V2 bot as the signed-in user.

{"message": "Show me all photos of foxes spotted yesterday"}
-> {"messages": [...], "intent": "FindSightings", "state": "Fulfilled",
    "slots": {"species": "fox", "date": "2026-10-26"}, "files": [<file with signed links>]}

Each user has their own Lex session (their Cognito sub), so follow-up answers ("a fox")
fill the slot the bot asked for. The fulfilment function leaves the matching file IDs in
the session; they are turned into time-limited links here, for the web UI to show.
"""
import json
import os

import boto3
from botocore.config import Config

from eco_common.files import can_view_file, describe_file, get_files
from eco_common.http import json_response, parse_json_body, user_claims

lex = boto3.client("lexv2-runtime")
s3 = boto3.client("s3", config=Config(signature_version="s3v4"))
MAX_MESSAGE = 1024
RESULT_INTENTS = {"FindSightings", "FindUploads", "FindLostPet"}


def slot_summary(slots):
    summary = {}
    for name, slot in (slots or {}).items():
        value = (slot or {}).get("value") or {}
        resolved = value.get("resolvedValues") or []
        if resolved or value.get("interpretedValue"):
            summary[name] = resolved[0] if resolved else value["interpretedValue"]
    return summary


def result_files(session, viewer_sub):
    """Authorise Lex's file IDs before issuing presigned links (defence in depth)."""
    try:
        results = json.loads((session.get("sessionAttributes") or {}).get("results") or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(results, list):
        return []
    results = [r for r in results[:10] if isinstance(r, dict) and isinstance(r.get("sha256"), str)]
    by_sha = {item["sha256"]: item for item in get_files([r["sha256"] for r in results])}
    files = []
    for result in results:
        item = by_sha.get(result["sha256"])
        if item and can_view_file(item, viewer_sub):
            files.append({**describe_file(s3, item), **({"score": result["score"]} if "score" in result else {})})
    return files


def handler(event, context):
    body = parse_json_body(event)
    message = str((body or {}).get("message", "")).strip()
    if not message or len(message) > MAX_MESSAGE:
        return json_response(400, {"message": f'"message" must be 1 to {MAX_MESSAGE} characters.'})

    response = lex.recognize_text(
        botId=os.environ["BOT_ID"], botAliasId=os.environ["BOT_ALIAS_ID"], localeId=os.environ["BOT_LOCALE"],
        sessionId=user_claims(event)["sub"], text=message,
        # Lex resolves "yesterday" in this zone; the fulfilment function uses the same one.
        requestAttributes={"x-amz-lex:time-zone": os.environ.get("TIME_ZONE", "Australia/Melbourne")},
    )
    session = response.get("sessionState") or {}
    intent = session.get("intent") or {}
    answered = intent.get("state") == "Fulfilled" and intent.get("name") in RESULT_INTENTS
    return json_response(200, {
        "messages": [m["content"] for m in response.get("messages", []) if m.get("content")],
        "intent": intent.get("name"),
        "state": intent.get("state"),
        "slots": slot_summary(intent.get("slots")),
        "files": result_files(session, user_claims(event)["sub"]) if answered else [],
    })
