"""Constants and fakes imported by the Google Cloud tests (conftest.py's module name is not unique)."""
import pathlib
from types import SimpleNamespace

import jwt

ROOT = pathlib.Path(__file__).resolve().parents[2]
REGION = "ap-southeast-2"
POOL_ID = "ap-southeast-2_TestPool"
ISSUER = f"https://cognito-idp.{REGION}.amazonaws.com/{POOL_ID}"
WEB_CLIENT_ID = "web-client"
MACHINE_CLIENT_ID = "machine-client"


class FakeJwksClient:
    """Stands in for PyJWKClient: returns the public key that matches the token's key ID."""

    def __init__(self, keys):
        self.keys = keys

    def get_signing_key_from_jwt(self, token):
        kid = jwt.get_unverified_header(token)["kid"]
        if kid not in self.keys:
            raise jwt.PyJWKClientError(f"Unknown key ID {kid}")
        return SimpleNamespace(key=self.keys[kid])
