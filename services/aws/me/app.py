"""GET /me: return the signed-in user's profile from the Cognito ID token.

The Cognito authorizer has already verified the token, so a request without a valid
token never reaches this function (API Gateway answers 401).
"""
from eco_common.http import email_verified, json_response, user_claims


def handler(event, context):
    claims = user_claims(event)
    return json_response(200, {
        "sub": claims.get("sub"),
        "email": claims.get("email"),
        "firstName": claims.get("given_name"),
        "lastName": claims.get("family_name"),
        "emailVerified": email_verified(claims),
    })
