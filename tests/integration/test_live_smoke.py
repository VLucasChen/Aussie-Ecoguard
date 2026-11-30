"""End-to-end smoke test against a *deployed* Aussie EcoGuard (real AWS and Google Cloud, no mocks).

It signs in as a dedicated test user, uploads one fox photo, waits for the pipeline (S3 -> EventBridge -> tagger ->
Cloud Run detector -> DynamoDB) to tag it, queries it back, then deletes it. It catches what the moto tests cannot:
IAM permissions, event rules, the cross-cloud token check, presigned URLs and the real detector.

Skipped unless these environment variables are set (see docs/INTEGRATION_TESTS.md):

    ECOGUARD_API_URL            https://<id>.execute-api.<region>.amazonaws.com/<stage>
    ECOGUARD_SEARCH_URL         https://<service>.run.app
    ECOGUARD_USER_POOL_ID       Cognito user pool id
    ECOGUARD_CLIENT_ID          Cognito app client id (the browser client)
    ECOGUARD_REGION             AWS region of the user pool
    ECOGUARD_TEST_USER          e-mail of an existing, verified test user (permanent password)
    ECOGUARD_TEST_PASSWORD      that user's password (never commit it; use a CI secret)

Run:  pytest tests/integration -v        (one fox upload; cold start of the detector can take about a minute)
"""
import hashlib
import json
import os
import pathlib
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

REQUIRED = ["ECOGUARD_API_URL", "ECOGUARD_SEARCH_URL", "ECOGUARD_USER_POOL_ID", "ECOGUARD_CLIENT_ID",
            "ECOGUARD_REGION", "ECOGUARD_TEST_USER", "ECOGUARD_TEST_PASSWORD"]
pytestmark = pytest.mark.skipif(
    any(not os.environ.get(name) for name in REQUIRED),
    reason="set the ECOGUARD_* variables to run the live smoke test (see docs/INTEGRATION_TESTS.md)")

ROOT = pathlib.Path(__file__).resolve().parents[2]
FOX_PHOTO = ROOT / "web/public/demo/photos/326263979.jpg"   # a clear fox, from the evaluation set
PIPELINE_TIMEOUT = int(os.environ.get("ECOGUARD_PIPELINE_TIMEOUT", "300"))


def call(method, url, token=None, body=None, bearer=False, raw=None, headers=None):
    """Return (status, parsed JSON or text). The API Gateway authorizer takes the bare ID token, Cloud Run a Bearer."""
    head = dict(headers or {})
    if body is not None:
        head["Content-Type"] = "application/json"
    if token:
        head["Authorization"] = f"Bearer {token}" if bearer else token
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    request = urllib.request.Request(url, data=data, headers=head, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            text = response.read()
            status = response.status
    except urllib.error.HTTPError as err:
        text, status = err.read(), err.code
    try:
        return status, json.loads(text or b"{}")
    except ValueError:
        return status, text.decode(errors="replace")


@pytest.fixture(scope="module")
def api():
    return os.environ["ECOGUARD_API_URL"].rstrip("/")


@pytest.fixture(scope="module")
def search():
    return os.environ["ECOGUARD_SEARCH_URL"].rstrip("/")


@pytest.fixture(scope="module")
def token():
    from pycognito import Cognito

    user = Cognito(os.environ["ECOGUARD_USER_POOL_ID"], os.environ["ECOGUARD_CLIENT_ID"],
                   user_pool_region=os.environ["ECOGUARD_REGION"], username=os.environ["ECOGUARD_TEST_USER"])
    user.authenticate(password=os.environ["ECOGUARD_TEST_PASSWORD"])
    return user.id_token


@pytest.fixture(scope="module")
def uploaded(api, token):
    """Upload a fox photo whose bytes are unique to this run (so the duplicate check never fires by accident)."""
    data = FOX_PHOTO.read_bytes() + b"\xff\xfe" + secrets.token_bytes(16)   # trailing bytes: still a valid JPEG
    sha = hashlib.sha256(data).hexdigest()
    body = {"sha256": sha, "contentType": "image/jpeg", "size": len(data), "fileName": "smoke-fox.jpg",
            "visibility": "private"}
    status, answer = call("POST", f"{api}/uploads", token, body)
    assert status == 201, answer
    request = urllib.request.Request(answer["uploadUrl"], data=data, method="PUT", headers=answer["headers"])
    with urllib.request.urlopen(request, timeout=120) as response:
        assert response.status == 200
    record = {"sha256": sha, "body": body, "fileUrl": answer["fileUrl"]}
    yield record
    call("POST", f"{api}/files/delete", token, {"urls": [answer["fileUrl"]]})     # clean up even when a test failed


def wait_until_processed(api, token, sha):
    deadline = time.time() + PIPELINE_TIMEOUT
    status, body = 0, {}
    while time.time() < deadline:
        status, body = call("GET", f"{api}/uploads/{sha}", token)
        if status == 200 and body.get("status") in ("READY", "INVALID"):
            return body
        time.sleep(5)
    pytest.fail(f"not processed within {PIPELINE_TIMEOUT}s: HTTP {status} {body}")


def test_protected_routes_need_a_token(api):
    status, _ = call("GET", f"{api}/me")
    assert status == 401


def test_aws_accepts_the_cognito_token(api, token):
    status, body = call("GET", f"{api}/me", token)
    assert status == 200, body
    assert body.get("email") == os.environ["ECOGUARD_TEST_USER"].lower()


def test_google_cloud_accepts_the_same_token(search, token):
    status, body = call("GET", f"{search}/whoami", token, bearer=True)
    assert status == 200, body
    assert body.get("cloud") == "gcp"
    assert body.get("email") == os.environ["ECOGUARD_TEST_USER"].lower()


def test_google_cloud_rejects_a_missing_token(search):
    status, _ = call("GET", f"{search}/whoami")
    assert status in (401, 403)


def test_upload_is_tagged_by_the_real_pipeline(api, token, uploaded):
    result = wait_until_processed(api, token, uploaded["sha256"])
    assert result["status"] == "READY", result
    assert result["tags"].get("fox", 0) >= 1, result


def test_tag_query_finds_the_file_with_working_links(api, token, uploaded):
    wait_until_processed(api, token, uploaded["sha256"])
    status, body = call("POST", f"{api}/query/tags", token, {"fox": 1})
    assert status == 200, body
    files = body if isinstance(body, list) else body.get("files") or body.get("results") or []
    mine = [f for f in files if f.get("sha256") == uploaded["sha256"]]
    assert mine, "the uploaded file is not in the query result"
    for key in ("thumbnailSignedUrl", "fileSignedUrl"):      # presigned links must really open (the AccessDenied bug)
        with urllib.request.urlopen(mine[0][key], timeout=60) as response:
            assert response.status == 200 and int(response.headers.get("Content-Length", "1")) > 0


def test_same_file_again_is_a_duplicate(api, token, uploaded):
    wait_until_processed(api, token, uploaded["sha256"])
    status, _ = call("POST", f"{api}/uploads", token, uploaded["body"])
    assert status == 409


def test_a_corrupted_image_is_rejected(api, token):
    data = b"this is not a jpeg " + secrets.token_bytes(32)
    sha = hashlib.sha256(data).hexdigest()
    body = {"sha256": sha, "contentType": "image/jpeg", "size": len(data), "fileName": "broken.jpg",
            "visibility": "private"}
    status, answer = call("POST", f"{api}/uploads", token, body)
    assert status == 201, answer
    try:
        request = urllib.request.Request(answer["uploadUrl"], data=data, method="PUT", headers=answer["headers"])
        urllib.request.urlopen(request, timeout=60).close()
        result = wait_until_processed(api, token, sha)
        assert result["status"] == "INVALID", result
    finally:
        call("POST", f"{api}/files/delete", token, {"urls": [answer["fileUrl"]]})


def test_delete_removes_the_file(api, token, uploaded):
    wait_until_processed(api, token, uploaded["sha256"])
    status, body = call("POST", f"{api}/files/delete", token, {"urls": [uploaded["fileUrl"]]})
    assert status == 200, body
    status, body = call("POST", f"{api}/query/tags", token, {"fox": 1})
    files = body if isinstance(body, list) else body.get("files") or body.get("results") or []
    assert uploaded["sha256"] not in [f.get("sha256") for f in files]
    status, _ = call("GET", f"{api}/uploads/{uploaded['sha256']}", token)
    assert status == 404
