import json

from aws_helpers import api_event, load_function


def test_returns_profile_from_token_claims():
    module = load_function("me")
    claims = {"sub": "abc", "email": "a@b.com", "given_name": "Ada", "family_name": "Lee",
              "email_verified": "true"}

    response = module.handler(api_event("", claims), None)

    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {
        "sub": "abc", "email": "a@b.com", "firstName": "Ada", "lastName": "Lee", "emailVerified": True,
    }
