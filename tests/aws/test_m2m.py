import base64
import io
import json
import urllib.parse

import boto3
import pytest
from moto import mock_aws

from eco_common import m2m


@pytest.fixture
def machine_client(monkeypatch):
    with mock_aws():
        idp = boto3.client("cognito-idp")
        pool_id = idp.create_user_pool(PoolName="test")["UserPool"]["Id"]
        client = idp.create_user_pool_client(UserPoolId=pool_id, ClientName="machine",
                                             GenerateSecret=True)["UserPoolClient"]
        monkeypatch.setenv("USER_POOL_ID", pool_id)
        monkeypatch.setenv("M2M_CLIENT_ID", client["ClientId"])
        monkeypatch.setenv("TOKEN_ENDPOINT", "https://example.auth.ap-southeast-2.amazoncognito.com/oauth2/token")
        monkeypatch.setenv("M2M_SCOPE", "ecoguard-ml/detect")
        m2m.clear_cache()
        yield client
        m2m.clear_cache()


def fake_token_endpoint(monkeypatch, tokens):
    requests = []

    def urlopen(request, timeout):
        requests.append(request)
        return io.BytesIO(json.dumps({"access_token": tokens.pop(0), "expires_in": 3600}).encode())

    monkeypatch.setattr(m2m.urllib.request, "urlopen", urlopen)
    return requests


def test_requests_token_with_client_credentials(machine_client, monkeypatch):
    requests = fake_token_endpoint(monkeypatch, ["token-1"])

    assert m2m.get_access_token(now=lambda: 1000) == "token-1"

    request = requests[0]
    assert request.full_url.endswith("/oauth2/token")
    expected = base64.b64encode(f"{machine_client['ClientId']}:{machine_client['ClientSecret']}".encode()).decode()
    assert request.get_header("Authorization") == f"Basic {expected}"
    assert urllib.parse.parse_qs(request.data.decode()) == {
        "grant_type": ["client_credentials"], "scope": ["ecoguard-ml/detect"]}


def test_token_is_cached_until_close_to_expiry(machine_client, monkeypatch):
    requests = fake_token_endpoint(monkeypatch, ["token-1", "token-2"])

    assert m2m.get_access_token(now=lambda: 1000) == "token-1"
    assert m2m.get_access_token(now=lambda: 1000 + 3000) == "token-1"
    assert m2m.get_access_token(now=lambda: 1000 + 3550) == "token-2"
    assert len(requests) == 2
