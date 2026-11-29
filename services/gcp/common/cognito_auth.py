"""Verify AWS Cognito tokens inside the Google Cloud services (spec section 3: cross-cloud token passing).

Cognito signs its tokens with RS256 and publishes the public keys (JWKS) at
<issuer>/.well-known/jwks.json, so Google Cloud needs no shared secret to verify them.

* Users send their Cognito ID token (token_use = "id", aud = web app client ID).
* AWS Lambda sends a machine-to-machine access token (token_use = "access",
  client_id = machine client ID, scope contains the required scope).
"""
import logging

import jwt
from jwt import PyJWKClient

logger = logging.getLogger("cognito_auth")

# Cognito and Google Cloud keep time separately. Without a margin, a token issued a second or two
# "in the future" by our clock (or one that expired a moment ago) is refused with a 401, which a
# retry a few seconds later happens to fix. Ten seconds is the usual allowance.
CLOCK_LEEWAY_SECONDS = 10


class AuthError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def bearer_token(authorization_header):
    """Extract the token from an "Authorization: Bearer <token>" header."""
    scheme, _, token = (authorization_header or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthError(401, "Missing bearer token.")
    return token.strip()


class CognitoVerifier:
    def __init__(self, region, user_pool_id, jwks_client=None):
        self.issuer = f"https://cognito-idp.{region}.amazonaws.com/{user_pool_id}"
        # PyJWKClient caches the keys and refetches only when it meets an unknown key ID.
        self.jwks_client = jwks_client or PyJWKClient(f"{self.issuer}/.well-known/jwks.json")

    def _signing_key(self, token):
        """The public key for this token. Cognito's key server being unreachable is our problem,
        not a bad token: it is retried once and reported as 503, so clients do not treat it as a
        sign-in failure."""
        for attempt in (1, 2):
            try:
                return self.jwks_client.get_signing_key_from_jwt(token).key
            except jwt.PyJWKClientConnectionError as err:
                logger.warning("Could not fetch Cognito's public keys (attempt %d): %s", attempt, err)
                if attempt == 2:
                    raise AuthError(503, "Authentication is temporarily unavailable, please retry.") from err

    def _decode(self, token, audience=None):
        try:
            return jwt.decode(
                token,
                self._signing_key(token),
                algorithms=["RS256"],
                issuer=self.issuer,
                audience=audience,
                leeway=CLOCK_LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss", "token_use"], "verify_aud": audience is not None},
            )
        except jwt.PyJWTError as err:
            # The response stays generic; the reason (the error's class, never the token) goes to the log.
            logger.warning("Token refused: %s", type(err).__name__)
            raise AuthError(401, "Invalid authentication token.") from err

    def verify_user(self, token, client_id):
        """Verify a user's ID token issued to the web app client."""
        claims = self._decode(token, audience=client_id)
        if claims["token_use"] != "id":
            raise AuthError(401, "An ID token is required.")
        return claims

    def verify_machine(self, token, client_id, required_scope):
        """Verify a client-credentials access token issued to the machine client."""
        claims = self._decode(token)
        if claims["token_use"] != "access" or claims.get("client_id") != client_id:
            raise AuthError(401, "A machine access token from the trusted client is required.")
        if required_scope not in str(claims.get("scope", "")).split():
            raise AuthError(403, f"Missing scope {required_scope}.")
        return claims
