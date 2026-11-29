"""Helpers shared by the API Lambda functions (API Gateway REST proxy integration)."""
import json
import os


def json_response(status, body):
    """Build an API Gateway proxy response.

    Browsers may read it only from the configured web origin; there is no wildcard
    default. CORS is not authentication: the Cognito authorizer still checks every token.
    """
    headers = {"Content-Type": "application/json"}
    allowed_origin = os.environ.get("ALLOWED_ORIGIN", "").rstrip("/")
    if allowed_origin and allowed_origin != "*":
        headers["Access-Control-Allow-Origin"] = allowed_origin
    return {"statusCode": status, "headers": headers, "body": json.dumps(body)}


def parse_json_body(event, allow_list=False):
    """Return the request body as a dict (or a list, if allowed), or None if it is neither."""
    try:
        data = json.loads(event.get("body") or "{}")
    except (TypeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) or (allow_list and isinstance(data, list)) else None


def user_claims(event):
    """Claims of the Cognito ID token checked by the API Gateway authorizer."""
    return ((event.get("requestContext") or {}).get("authorizer") or {}).get("claims") or {}


def email_verified(claims):
    # REST API authorizers pass every claim as a string.
    return str(claims.get("email_verified", "")).lower() == "true"
