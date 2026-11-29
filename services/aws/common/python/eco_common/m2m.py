"""Cognito machine-to-machine (client credentials) access tokens for calling Google Cloud services.

Environment: USER_POOL_ID, M2M_CLIENT_ID, TOKEN_ENDPOINT, M2M_SCOPE.
The client secret is read with DescribeUserPoolClient, so it is never stored in code or
environment variables. Tokens are cached until shortly before they expire.
"""
import base64
import json
import os
import time
import urllib.parse
import urllib.request

import boto3

EXPIRY_MARGIN_SECONDS = 60

_cache = {"token": None, "expires_at": 0.0}
_secret = {"value": None}


def _client_secret():
    if _secret["value"] is None:
        response = boto3.client("cognito-idp").describe_user_pool_client(
            UserPoolId=os.environ["USER_POOL_ID"], ClientId=os.environ["M2M_CLIENT_ID"])
        _secret["value"] = response["UserPoolClient"]["ClientSecret"]
    return _secret["value"]


def get_access_token(now=time.time):
    """Return a valid access token, requesting a new one when the cached token is about to expire."""
    if _cache["token"] and _cache["expires_at"] - EXPIRY_MARGIN_SECONDS > now():
        return _cache["token"]

    client_id = os.environ["M2M_CLIENT_ID"]
    basic = base64.b64encode(f"{client_id}:{_client_secret()}".encode()).decode()
    request = urllib.request.Request(
        os.environ["TOKEN_ENDPOINT"],
        data=urllib.parse.urlencode(
            {"grant_type": "client_credentials", "scope": os.environ["M2M_SCOPE"]}).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded", "Authorization": f"Basic {basic}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.load(response)

    _cache["token"] = payload["access_token"]
    _cache["expires_at"] = now() + int(payload.get("expires_in", 3600))
    return _cache["token"]


def clear_cache():
    """Forget the cached token and secret (used by tests)."""
    _cache.update(token=None, expires_at=0.0)
    _secret["value"] = None
