import time

import jwt
import pytest

from cognito_auth import AuthError, CognitoVerifier, bearer_token
from gcp_helpers import ISSUER, MACHINE_CLIENT_ID, POOL_ID, REGION, WEB_CLIENT_ID

SCOPE = "ecoguard-ml/detect"


@pytest.fixture
def verifier(jwks_client):
    return CognitoVerifier(REGION, POOL_ID, jwks_client=jwks_client)


def test_issuer_and_jwks_url_follow_cognito_format():
    assert CognitoVerifier(REGION, POOL_ID).issuer == ISSUER


def test_valid_user_token(verifier, make_token):
    claims = verifier.verify_user(make_token(), WEB_CLIENT_ID)
    assert claims["email"] == "ranger@example.com"


@pytest.mark.parametrize("overrides", [
    {"aud": "another-app"},                        # issued to a different app client
    {"iss": "https://evil.example.com/pool"},      # not our user pool
    {"exp": int(time.time()) - 60},                # expired (beyond the clock allowance)
    {"token_use": None},                           # missing token_use
    {"token_use": "access"},                       # access token instead of ID token
])
def test_rejected_user_tokens(verifier, make_token, overrides):
    with pytest.raises(AuthError) as err:
        verifier.verify_user(make_token(**overrides), WEB_CLIENT_ID)
    assert err.value.status == 401


def test_token_signed_by_another_key_is_rejected(verifier, make_token, signing_keys):
    _, attacker = signing_keys
    with pytest.raises(AuthError) as err:
        verifier.verify_user(make_token(key=attacker), WEB_CLIENT_ID)
    assert err.value.status == 401


def test_token_with_unknown_key_id_is_rejected(verifier, make_token):
    with pytest.raises(AuthError):
        verifier.verify_user(make_token(kid="unknown"), WEB_CLIENT_ID)


def test_valid_machine_token(verifier, make_token):
    claims = verifier.verify_machine(make_token(kind="access"), MACHINE_CLIENT_ID, SCOPE)
    assert claims["client_id"] == MACHINE_CLIENT_ID


def test_machine_token_without_scope_is_forbidden(verifier, make_token):
    with pytest.raises(AuthError) as err:
        verifier.verify_machine(make_token(kind="access", scope="other/scope"), MACHINE_CLIENT_ID, SCOPE)
    assert err.value.status == 403


@pytest.mark.parametrize("token_kind, overrides", [
    ("access", {"client_id": "someone-else"}),
    ("id", {}),
])
def test_rejected_machine_tokens(verifier, make_token, token_kind, overrides):
    with pytest.raises(AuthError) as err:
        verifier.verify_machine(make_token(kind=token_kind, **overrides), MACHINE_CLIENT_ID, SCOPE)
    assert err.value.status == 401


@pytest.mark.parametrize("header", [None, "", "Basic abc", "Bearer ", "token-only"])
def test_bearer_token_requires_bearer_scheme(header):
    with pytest.raises(AuthError):
        bearer_token(header)


def test_bearer_token_extracts_token():
    assert bearer_token("Bearer abc.def.ghi") == "abc.def.ghi"


@pytest.mark.parametrize("bad_token", ["", "not-a-jwt", "a.b.c"])
def test_malformed_user_token_rejected_without_details(verifier, bad_token):
    with pytest.raises(AuthError) as exc:
        verifier.verify_user(bad_token, WEB_CLIENT_ID)
    assert exc.value.status == 401
    assert exc.value.message == "Invalid authentication token."


def test_machine_access_token_rejected_for_user_api(verifier, make_token):
    with pytest.raises(AuthError) as exc:
        verifier.verify_user(make_token(kind="access"), WEB_CLIENT_ID)
    assert exc.value.status == 401


def test_user_id_token_rejected_for_machine_api(verifier, make_token):
    with pytest.raises(AuthError) as exc:
        verifier.verify_machine(make_token(), MACHINE_CLIENT_ID, SCOPE)
    assert exc.value.status == 401


def test_small_clock_differences_are_tolerated(verifier, make_token):
    now = int(time.time())
    # Our clock a couple of seconds behind Cognito's: issued "in the future" / expired a moment ago.
    assert verifier.verify_user(make_token(iat=now + 3, exp=now + 903), WEB_CLIENT_ID)["sub"] == "user-1"
    assert verifier.verify_user(make_token(iat=now - 903, exp=now - 3), WEB_CLIENT_ID)["sub"] == "user-1"


def test_a_token_from_the_future_is_still_refused_beyond_the_allowance(verifier, make_token):
    now = int(time.time())
    with pytest.raises(AuthError) as err:
        verifier.verify_user(make_token(iat=now + 120, exp=now + 1020), WEB_CLIENT_ID)
    assert err.value.status == 401


class FlakyJwks:
    """Fails to reach Cognito's key server a set number of times, then answers."""

    def __init__(self, inner, failures):
        self.inner, self.failures, self.calls = inner, failures, 0

    def get_signing_key_from_jwt(self, token):
        self.calls += 1
        if self.calls <= self.failures:
            raise jwt.PyJWKClientConnectionError("connection reset")
        return self.inner.get_signing_key_from_jwt(token)


def test_one_failed_key_fetch_is_retried(jwks_client, make_token):
    flaky = FlakyJwks(jwks_client, failures=1)
    claims = CognitoVerifier(REGION, POOL_ID, jwks_client=flaky).verify_user(make_token(), WEB_CLIENT_ID)
    assert claims["sub"] == "user-1" and flaky.calls == 2


def test_an_unreachable_key_server_is_a_503_not_a_bad_token(jwks_client, make_token):
    flaky = FlakyJwks(jwks_client, failures=5)
    with pytest.raises(AuthError) as err:
        CognitoVerifier(REGION, POOL_ID, jwks_client=flaky).verify_user(make_token(), WEB_CLIENT_ID)
    assert err.value.status == 503 and flaky.calls == 2


def test_refusals_are_logged_by_reason_without_the_token(verifier, make_token, caplog):
    token = make_token(exp=int(time.time()) - 60)
    with caplog.at_level("WARNING", logger="cognito_auth"), pytest.raises(AuthError):
        verifier.verify_user(token, WEB_CLIENT_ID)
    assert "ExpiredSignatureError" in caplog.text and token not in caplog.text
