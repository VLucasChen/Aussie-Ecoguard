import pathlib
import sys
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = pathlib.Path(__file__).resolve().parents[2]
# In the container the shared modules sit next to main.py (see services/gcp/deploy.sh).
sys.path.insert(0, str(ROOT / "services" / "gcp" / "common"))

from gcp_helpers import ISSUER, MACHINE_CLIENT_ID, WEB_CLIENT_ID, FakeJwksClient


@pytest.fixture(scope="session")
def signing_keys():
    trusted = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    attacker = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return trusted, attacker


@pytest.fixture
def jwks_client(signing_keys):
    trusted, _ = signing_keys
    return FakeJwksClient({"trusted-kid": trusted.public_key()})


@pytest.fixture
def make_token(signing_keys):
    trusted, _ = signing_keys

    def factory(kind="id", key=None, kid="trusted-kid", **overrides):
        now = int(time.time())
        claims = {"sub": "user-1", "iss": ISSUER, "iat": now, "exp": now + 900}
        if kind == "id":
            claims.update(token_use="id", aud=WEB_CLIENT_ID, email="ranger@example.com",
                          given_name="Ada", family_name="Lee")
        else:
            claims.update(token_use="access", client_id=MACHINE_CLIENT_ID, scope="ecoguard-ml/detect")
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, key or trusted, algorithm="RS256", headers={"kid": kid})

    return factory
