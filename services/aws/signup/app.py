"""POST /signup (public): create a Cognito user from email, first name and last name.

Cognito emails the user a temporary password. On first sign-in the user must choose
their own password, then verify their email address with a code.
"""
import os
import re

import boto3
from botocore.exceptions import ClientError

from eco_common.http import json_response, parse_json_body

cognito = boto3.client("cognito-idp")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_NAME_LENGTH = 50


def handler(event, context):
    data = parse_json_body(event)
    if data is None:
        return json_response(400, {"message": "Request body must be a JSON object."})

    email = str(data.get("email", "")).strip().lower()
    first_name = str(data.get("firstName", "")).strip()
    last_name = str(data.get("lastName", "")).strip()

    if not EMAIL_RE.match(email):
        return json_response(400, {"message": "A valid email address is required."})
    if not first_name or not last_name:
        return json_response(400, {"message": "First name and last name are required."})
    if len(first_name) > MAX_NAME_LENGTH or len(last_name) > MAX_NAME_LENGTH:
        return json_response(400, {"message": f"Names must be at most {MAX_NAME_LENGTH} characters."})

    try:
        cognito.admin_create_user(
            UserPoolId=os.environ["USER_POOL_ID"],
            Username=email,
            UserAttributes=[
                {"Name": "email", "Value": email},
                {"Name": "given_name", "Value": first_name},
                {"Name": "family_name", "Value": last_name},
            ],
            DesiredDeliveryMediums=["EMAIL"],
        )
    except ClientError as err:
        code = err.response["Error"]["Code"]
        if code == "UsernameExistsException":
            return json_response(409, {"message": "An account with this email already exists."})
        if code == "InvalidParameterException":
            return json_response(400, {"message": "The sign-up details were rejected."})
        raise

    return json_response(201, {
        "message": "Account created. Check your email for a temporary password, "
                   "then sign in to choose your own password.",
    })
