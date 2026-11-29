"""Species alert subscriptions for the signed-in user (spec 4.4).

GET  /subscriptions                                    current species and status
POST /subscriptions  {"species": ["fox", "cane toad"]}  subscribe or change species
POST /subscriptions  {"species": []}                    unsubscribe

Only the user's own verified e-mail address (from the Cognito token) can be subscribed.
SNS sends a confirmation e-mail first; the subscription's filter policy limits alerts
to the chosen species.
"""
import json
import logging
import os
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

from eco_common.files import normalise_tag, table
from eco_common.http import email_verified, json_response, parse_json_body, user_claims

logger = logging.getLogger()
logger.setLevel(logging.INFO)

sns = boto3.client("sns")
MAX_SPECIES = 20
PENDING = "PendingConfirmation"


def find_subscription(email):
    """The topic's e-mail subscription for this address: its ARN, or "PendingConfirmation"; None if there is none.

    SNS keeps listing an address that was unsubscribed (through the link in a mail, say) for a while, with the
    text "Deleted" where the ARN should be. That is not a subscription: using it as an ARN made every save fail.
    """
    paginator = sns.get_paginator("list_subscriptions_by_topic")
    for page in paginator.paginate(TopicArn=os.environ["TOPIC_ARN"]):
        for subscription in page["Subscriptions"]:
            arn = subscription["SubscriptionArn"]
            if subscription["Protocol"] == "email" and subscription["Endpoint"].lower() == email \
                    and (arn == PENDING or arn.startswith("arn:")):
                return arn
    return None


def record_key(sub):
    return {"PK": f"USER#{sub}", "SK": "SUBSCRIPTION"}


def status_of(arn):
    if arn is None:
        return "none"
    return "pendingConfirmation" if arn == PENDING else "confirmed"


def get_subscription(claims):
    email = claims["email"].lower()
    record = table().get_item(Key=record_key(claims["sub"])).get("Item") or {}
    status = status_of(find_subscription(email))
    # The record outlives an unsubscribe made through the link in a mail, so with no subscription at SNS the
    # species it still holds are stale: show none, as SNS is the one that sends the mails.
    species = record.get("species", []) if status != "none" else []
    return json_response(200, {"email": email, "species": species, "status": status})


def set_subscription(claims, event):
    body = parse_json_body(event)
    species = (body or {}).get("species")
    if not isinstance(species, list) or len(species) > MAX_SPECIES:
        return json_response(400, {"message": f'"species" must be a list of at most {MAX_SPECIES} species.'})
    normalised = [normalise_tag(s) for s in species]
    if None in normalised:          # check before sorting: None cannot be sorted next to a name
        return json_response(400, {"message": "Every species must be a valid tag name."})
    names = sorted(set(normalised))

    email = claims["email"].lower()
    arn = find_subscription(email)
    record = table().get_item(Key=record_key(claims["sub"])).get("Item") or {}

    if not names:
        if arn and arn != PENDING:
            sns.unsubscribe(SubscriptionArn=arn)
        table().delete_item(Key=record_key(claims["sub"]))
        return json_response(200, {"email": email, "species": [], "status": "unsubscribed"})

    filter_policy = json.dumps({"species": names})
    if arn and arn != PENDING:
        sns.set_subscription_attributes(SubscriptionArn=arn, AttributeName="FilterPolicy",
                                        AttributeValue=filter_policy)
        status = "confirmed"
    elif arn == PENDING and record.get("species") != names:
        return json_response(409, {"message": "Confirm the subscription e-mail from AWS first, then change species."})
    else:
        # New subscription, or the same species again (SNS re-sends the confirmation e-mail).
        sns.subscribe(TopicArn=os.environ["TOPIC_ARN"], Protocol="email", Endpoint=email,
                      Attributes={"FilterPolicy": filter_policy}, ReturnSubscriptionArn=True)
        status = "pendingConfirmation"

    table().put_item(Item={**record_key(claims["sub"]), "email": email, "species": names,
                           "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    message = "Check your inbox and confirm the subscription." if status == "pendingConfirmation" else "Subscription updated."
    return json_response(200, {"email": email, "species": names, "status": status, "message": message})


def handler(event, context):
    claims = user_claims(event)
    if not claims.get("email") or not email_verified(claims):
        return json_response(403, {"message": "Verify your email address before subscribing."})
    try:
        if event.get("httpMethod") == "GET":
            return get_subscription(claims)
        return set_subscription(claims, event)
    except ClientError:
        logger.exception("SNS refused the request")
        return json_response(502, {"message": "The alert service could not be updated. Please try again in a moment."})
