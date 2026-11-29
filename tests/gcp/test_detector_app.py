import importlib.util
import io
import sys

import pytest

from cognito_auth import CognitoVerifier
from gcp_helpers import MACHINE_CLIENT_ID, POOL_ID, REGION, ROOT, WEB_CLIENT_ID

BUCKET_HOST = "media.s3.ap-southeast-2.amazonaws.com"
FOX = {"tags": {"fox": 1}, "animals": [{"species": "fox"}], "model": "4.0.3a"}


@pytest.fixture
def app(monkeypatch, jwks_client):
    monkeypatch.setenv("COGNITO_USER_POOL_ID", POOL_ID)
    monkeypatch.setenv("COGNITO_WEB_CLIENT_ID", WEB_CLIENT_ID)
    monkeypatch.setenv("COGNITO_MACHINE_CLIENT_ID", MACHINE_CLIENT_ID)
    monkeypatch.setenv("MEDIA_BUCKET_HOST", BUCKET_HOST)
    monkeypatch.syspath_prepend(str(ROOT / "services" / "gcp" / "detector"))
    sys.modules.pop("model", None)
    spec = importlib.util.spec_from_file_location("detector_main", ROOT / "services" / "gcp" / "detector" / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.verifier = CognitoVerifier(REGION, POOL_ID, jwks_client=jwks_client)
    seen = []

    def fake_detect(paths, config):
        seen.extend(open(p, "rb").read() for p in paths)
        return [FOX for _ in paths]

    monkeypatch.setattr(module.model, "detect", fake_detect)
    monkeypatch.setattr(module, "download", lambda url, path: open(path, "wb").write(b"jpeg:" + url.encode()))
    return module.app.test_client(), seen


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_detect_needs_the_machine_token(app, make_token):
    client, _ = app
    body = {"images": [{"id": "a", "url": f"https://{BUCKET_HOST}/images/a.jpg?X-Amz-Signature=x"}]}
    assert client.post("/detect", json=body).status_code == 401
    assert client.post("/detect", json=body, headers=auth(make_token())).status_code == 401       # user token
    response = client.post("/detect", json=body, headers=auth(make_token(kind="access")))
    assert response.status_code == 200
    assert response.get_json() == {"results": [{"id": "a", **FOX}]}


@pytest.mark.parametrize("url", [
    "http://media.s3.ap-southeast-2.amazonaws.com/images/a.jpg",       # not https
    "https://evil.example.com/images/a.jpg",                           # not our bucket
    "https://169.254.169.254/latest/meta-data/",                       # metadata server (SSRF)
])
def test_detect_only_fetches_from_the_media_bucket(app, make_token, url):
    client, _ = app
    response = client.post("/detect", json={"images": [{"id": "a", "url": url}]}, headers=auth(make_token(kind="access")))
    assert response.status_code == 400


def test_detect_limits_batch_size(app, make_token):
    client, _ = app
    images = [{"id": str(i), "url": f"https://{BUCKET_HOST}/frames/x/{i}.jpg"} for i in range(17)]
    assert client.post("/detect", json={"images": images}, headers=auth(make_token(kind="access"))).status_code == 400


def test_detect_upload_takes_a_user_token_and_keeps_nothing(app, make_token, tmp_path):
    client, seen = app
    data = {"file": (io.BytesIO(b"my lost dog"), "dog.jpg")}
    assert client.post("/detect-upload", data=data, content_type="multipart/form-data",
                       headers=auth(make_token(kind="access"))).status_code == 401
    data = {"file": (io.BytesIO(b"my lost dog"), "dog.jpg")}
    response = client.post("/detect-upload", data=data, content_type="multipart/form-data", headers=auth(make_token()))
    assert response.status_code == 200
    assert response.get_json()["results"][0]["tags"] == {"fox": 1}
    assert seen == [b"my lost dog"]


def test_detect_upload_takes_video_frames_in_one_request(app, make_token):
    client, seen = app
    data = {"file": [(io.BytesIO(f"frame {n}".encode()), f"{n:04d}.jpg") for n in range(3)]}
    response = client.post("/detect-upload", data=data, content_type="multipart/form-data", headers=auth(make_token()))
    assert [r["id"] for r in response.get_json()["results"]] == ["0000.jpg", "0001.jpg", "0002.jpg"]
    assert seen == [b"frame 0", b"frame 1", b"frame 2"]


def test_detect_upload_needs_a_file(app, make_token):
    client, _ = app
    assert client.post("/detect-upload", data={}, content_type="multipart/form-data",
                       headers=auth(make_token())).status_code == 400


def test_health_is_ok_only_when_the_model_files_are_there(app, monkeypatch):
    client, _ = app
    monkeypatch.setattr(client.application.view_functions["health"].__globals__["model"], "missing_model_files", lambda: [])
    assert client.get("/health").get_json()["status"] == "ok"
    monkeypatch.setattr(client.application.view_functions["health"].__globals__["model"], "missing_model_files",
                        lambda: ["/models/speciesnet/4.0.3a/info.json"])
    response = client.get("/health")
    assert response.status_code == 503
    assert response.get_json() == {"status": "model files missing", "missing": ["/models/speciesnet/4.0.3a/info.json"]}


def test_a_refused_url_reports_only_its_host(app, make_token):
    client, _ = app
    url = "https://media.s3.amazonaws.com/images/x.jpg?X-Amz-Signature=secret"       # global host, not the regional one
    response = client.post("/detect", json={"images": [{"id": "a", "url": url}]}, headers=auth(make_token(kind="access")))
    assert response.status_code == 400
    assert response.get_json()["rejectedHost"] == "media.s3.amazonaws.com" and "secret" not in response.get_data(as_text=True)


def test_ready_only_once_the_models_are_loaded(app, monkeypatch):
    client, _ = app
    warm = client.application.view_functions["ready"].__globals__["warm"]
    for state, status in [("not started", 503), ("loading", 503), ("failed", 500)]:
        warm.clear(), warm.update(state=state)
        response = client.get("/ready")
        assert response.status_code == status and response.get_json() == {"status": state}
    warm.clear(), warm.update(state="ready", copySeconds=40.0, loadSeconds=30.0)
    assert client.get("/ready").get_json() == {"state": "ready", "copySeconds": 40.0, "loadSeconds": 30.0}


def test_start_warm_up_runs_in_the_background_and_reports_failures(app, monkeypatch):
    client, _ = app
    module_globals = client.application.view_functions["ready"].__globals__
    done = []

    def slow_then_fail():
        done.append("ran")
        raise RuntimeError("no weights")

    monkeypatch.setattr(module_globals["model"], "warm_up", slow_then_fail)
    module_globals["start_warm_up"]()
    for _ in range(100):
        if module_globals["warm"]["state"] == "failed":
            break
        import time
        time.sleep(0.01)
    assert done == ["ran"] and client.get("/ready").status_code == 500


def test_gunicorn_starts_the_warm_up_in_each_worker(monkeypatch):
    import types
    calls = []
    monkeypatch.setitem(sys.modules, "main", types.SimpleNamespace(start_warm_up=lambda: calls.append(1)))
    spec = importlib.util.spec_from_file_location("gunicorn_conf", ROOT / "services" / "gcp" / "detector" / "gunicorn.conf.py")
    conf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conf)
    conf.post_worker_init(worker=None)
    assert calls == [1]
