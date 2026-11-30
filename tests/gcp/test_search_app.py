import importlib.util

import pytest
from cognito_auth import CognitoVerifier
from gcp_helpers import POOL_ID, REGION, ROOT, WEB_CLIENT_ID


@pytest.fixture
def client(monkeypatch, jwks_client):
    monkeypatch.setenv("COGNITO_USER_POOL_ID", POOL_ID)
    monkeypatch.setenv("COGNITO_WEB_CLIENT_ID", WEB_CLIENT_ID)
    spec = importlib.util.spec_from_file_location("search_main", ROOT / "services" / "gcp" / "search" / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.verifier = CognitoVerifier(REGION, POOL_ID, jwks_client=jwks_client)
    test_client = module.app.test_client()
    test_client.module = module
    return test_client


def test_health_check_is_public(client):
    assert client.get("/health").status_code == 200


def test_whoami_requires_a_token(client):
    response = client.get("/whoami")
    assert response.status_code == 401


def test_whoami_returns_cognito_user(client, make_token):
    response = client.get("/whoami", headers={"Authorization": f"Bearer {make_token()}"})
    assert response.status_code == 200
    assert response.get_json() == {"cloud": "gcp", "sub": "user-1", "email": "ranger@example.com",
                                   "firstName": "Ada", "lastName": "Lee"}


def test_machine_token_is_not_accepted_as_user(client, make_token):
    response = client.get("/whoami", headers={"Authorization": f"Bearer {make_token(kind='access')}"})
    assert response.status_code == 401


def test_cors_preflight_needs_no_token_for_allowed_origin(client, monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGIN", "https://app.example.com")
    response = client.options("/whoami", headers={"Origin": "https://app.example.com"})
    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "https://app.example.com"
    assert response.headers["Access-Control-Allow-Headers"] == "Authorization, Content-Type"


def test_cors_does_not_allow_unknown_origin(client, monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGIN", "https://app.example.com")
    response = client.options("/whoami", headers={"Origin": "https://attacker.example"})
    assert response.status_code == 200
    assert "Access-Control-Allow-Origin" not in response.headers


def test_cors_is_restricted_by_default(client, monkeypatch):
    monkeypatch.delenv("ALLOWED_ORIGIN", raising=False)
    response = client.options("/whoami", headers={"Origin": "https://attacker.example"})
    assert "Access-Control-Allow-Origin" not in response.headers


def test_invalid_token_error_does_not_leak_validation_details(client):
    response = client.get("/whoami", headers={"Authorization": "Bearer bad-token"})
    assert response.status_code == 401
    assert response.get_json() == {"message": "Invalid authentication token."}


# ------------------------------------------------------------------ search routes
class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class FakeServices:
    """Stands in for the detector and the AWS API (requests.post)."""

    def __init__(self, detections, aws_status=200):
        self.detections, self.aws_status, self.calls = detections, aws_status, []

    def __call__(self, url, files=None, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "files": files, "json": json, "auth": headers["Authorization"]})
        if url.endswith("/detect-upload"):
            results = [{"id": name, **self.detections[n % len(self.detections)]}
                       for n, (_, (name, _, _)) in enumerate(files)]
            return FakeResponse(200, {"results": results})
        if self.aws_status != 200:
            return FakeResponse(self.aws_status, {"message": "Describe the pet."})
        if url.endswith("/query/tags"):
            return FakeResponse(200, {"query": dict.fromkeys(json, 1), "count": 1, "files": [{"sha256": "abc"}]})
        return FakeResponse(200, {"query": {}, "count": 1, "matches": [{"score": 0.9, "file": {"sha256": "abc"}}]})


@pytest.fixture
def services(client, monkeypatch):
    monkeypatch.setenv("DETECTOR_URL", "https://detector.example.run.app/")
    monkeypatch.setenv("AWS_API_URL", "https://api.example.com/dev")

    def install(detections, aws_status=200):
        fake = FakeServices(detections, aws_status)
        monkeypatch.setattr(client.module.requests, "post", fake)
        return fake

    return install


def post_file(client, token, path, name, data, mimetype, form=None):
    import io
    payload = {"file": (io.BytesIO(data), name, mimetype), **(form or {})}
    return client.post(path, data=payload, content_type="multipart/form-data",
                       headers={"Authorization": f"Bearer {token}"} if token else {})


def sample_video(tmp_path, seconds=25, fps=5):
    import cv2
    import numpy as np
    path = tmp_path / "clip.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (64, 48))
    for i in range(seconds * fps):
        writer.write(np.full((48, 64, 3), i % 255, dtype=np.uint8))
    writer.release()
    return path.read_bytes()


def test_search_by_image_finds_files_with_the_same_species(client, services, make_token):
    token = make_token()
    fake = services([{"tags": {"fox": 2, "rabbit": 1}, "animals": []}])
    response = post_file(client, token, "/search/by-file", "query.jpg", b"jpeg bytes", "image/jpeg")
    assert response.status_code == 200
    body = response.get_json()
    assert body["detectedTags"] == {"fox": 2, "rabbit": 1} and body["files"] == [{"sha256": "abc"}]
    detector, aws = fake.calls
    assert detector["url"] == "https://detector.example.run.app/detect-upload"
    assert detector["auth"] == f"Bearer {token}" and detector["files"][0][1][1] == b"jpeg bytes"
    assert aws["url"] == "https://api.example.com/dev/query/tags"
    assert aws["json"] == ["fox", "rabbit"]                 # the set of species, at least one of each
    assert aws["auth"] == token                             # the user's own token, raw for API Gateway


def test_search_by_video_checks_one_frame_per_10_seconds(client, services, make_token, tmp_path):
    fake = services([{"tags": {"fox": 1}}, {"tags": {"fox": 2, "cat": 1}}, {"tags": {}}])
    response = post_file(client, make_token(), "/search/by-file", "clip.mp4", sample_video(tmp_path), "video/mp4")
    body = response.get_json()
    assert response.status_code == 200 and body["fileType"] == "video" and body["framesChecked"] == 3
    assert body["detectedTags"] == {"fox": 2, "cat": 1}     # most seen in any one frame
    assert len(fake.calls[0]["files"]) == 3


def test_nothing_recognised_means_no_database_query(client, services, make_token):
    fake = services([{"tags": {}, "animals": []}])
    body = post_file(client, make_token(), "/search/by-file", "q.png", b"png", "image/png").get_json()
    assert body["count"] == 0 and body["detectedTags"] == {} and len(fake.calls) == 1


@pytest.mark.parametrize("name, mimetype, status", [("notes.txt", "text/plain", 415), ("", "image/jpeg", 400)])
def test_search_by_file_rejects_other_uploads(client, services, make_token, name, mimetype, status):
    services([{"tags": {}}])
    assert post_file(client, make_token(), "/search/by-file", name, b"x", mimetype).status_code == status


def test_bmp_queries_are_accepted(client, services, make_token):
    fake = services([{"tags": {"fox": 1}, "animals": []}])
    response = post_file(client, make_token(), "/search/by-file", "q.bmp", b"BM", "image/bmp")
    assert response.status_code == 200 and response.get_json()["detectedTags"] == {"fox": 1} and len(fake.calls) == 2


def test_search_routes_need_a_user_token(client, services):
    services([{"tags": {}}])
    assert post_file(client, None, "/search/by-file", "q.jpg", b"x", "image/jpeg").status_code == 401
    assert post_file(client, None, "/search/lost-pet", "q.jpg", b"x", "image/jpeg").status_code == 401


def test_unconfigured_detector_is_reported(client, services, make_token, monkeypatch):
    services([{"tags": {}}])
    monkeypatch.delenv("DETECTOR_URL")
    assert post_file(client, make_token(), "/search/by-file", "q.jpg", b"x", "image/jpeg").status_code == 503


CAT = {"species": "cat", "score": 0.97, "detectionScore": 0.9, "colour": "ginger", "colours": {"ginger": 0.8},
       "breed": "domestic shorthair", "breeds": {"domestic shorthair": 0.7}, "embedding": "AAA=", "bbox": [0, 0, 1, 1]}


def test_lost_pet_photo_is_described_and_matched_on_aws(client, services, make_token):
    fake = services([{"tags": {"cat": 1, "fox": 1}, "animals": [{"species": "fox", "score": 0.99}, CAT]}])
    response = post_file(client, make_token(), "/search/lost-pet", "tom.jpg", b"jpeg", "image/jpeg", {"days": "7"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["pet"] == {"species": "cat", "colour": "ginger", "breed": "domestic shorthair", "bbox": [0, 0, 1, 1]}
    assert body["count"] == 1 and body["days"] == 7
    aws = fake.calls[1]
    assert aws["url"].endswith("/query/lost-pet") and aws["json"]["days"] == 7
    assert aws["json"]["pet"] == {"species": "cat", "colours": {"ginger": 0.8},
                                  "breeds": {"domestic shorthair": 0.7}, "embedding": "AAA="}


def test_lost_pet_photo_without_a_pet(client, services, make_token):
    services([{"tags": {"fox": 1}, "animals": [{"species": "fox", "score": 0.99}]}])
    assert post_file(client, make_token(), "/search/lost-pet", "q.jpg", b"x", "image/jpeg").status_code == 422


def test_lost_pet_search_takes_photos_only(client, services, make_token, tmp_path):
    services([{"tags": {}}])
    response = post_file(client, make_token(), "/search/lost-pet", "clip.mp4", sample_video(tmp_path), "video/mp4")
    assert response.status_code == 415


def test_aws_refusals_are_passed_on(client, services, make_token):
    services([{"tags": {"cat": 1}, "animals": [CAT]}], aws_status=400)
    response = post_file(client, make_token(), "/search/lost-pet", "q.jpg", b"x", "image/jpeg")
    assert response.status_code == 400 and response.get_json() == {"message": "Describe the pet."}
