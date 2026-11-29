import json

import boto3
import pytest
from moto import mock_aws

from aws_helpers import api_event, load_function


@pytest.fixture
def signup(monkeypatch):
    with mock_aws():
        idp = boto3.client("cognito-idp")
        pool_id = idp.create_user_pool(PoolName="test", UsernameAttributes=["email"])["UserPool"]["Id"]
        monkeypatch.setenv("USER_POOL_ID", pool_id)
        yield load_function("signup"), idp, pool_id


def call(module, body):
    response = module.handler(api_event(body), None)
    return response["statusCode"], json.loads(response["body"])


def test_creates_user_with_names(signup):
    module, idp, pool_id = signup
    status, body = call(module, {"email": " Ranger@Example.com ", "firstName": "Ada", "lastName": "Lee"})

    assert status == 201
    assert "temporary password" in body["message"]
    user = idp.admin_get_user(UserPoolId=pool_id, Username="ranger@example.com")
    attributes = {a["Name"]: a["Value"] for a in user["UserAttributes"]}
    assert attributes["given_name"] == "Ada"
    assert attributes["family_name"] == "Lee"
    assert user["UserStatus"] == "FORCE_CHANGE_PASSWORD"


def test_duplicate_email_is_rejected(signup):
    module, _, _ = signup
    call(module, {"email": "a@b.com", "firstName": "A", "lastName": "B"})
    status, _ = call(module, {"email": "a@b.com", "firstName": "A", "lastName": "B"})
    assert status == 409


@pytest.mark.parametrize("body", [
    {"email": "not-an-email", "firstName": "A", "lastName": "B"},
    {"email": "a@b.com", "firstName": "", "lastName": "B"},
    {"email": "a@b.com", "firstName": "A"},
    {"email": "a@b.com", "firstName": "A" * 51, "lastName": "B"},
    "not json",
    "[1, 2]",
])
def test_invalid_input_is_rejected(signup, body):
    module, _, _ = signup
    status, _ = call(module, body)
    assert status == 400
