import importlib.util
import io
import json
import pathlib
import os
import stat
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.setenv("ECOGUARD_HOME", str(tmp_path / "home"))
    spec = importlib.util.spec_from_file_location("auth_cli", ROOT / "tools" / "auth_cli.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._write_private(module.CONFIG_FILE, {
        "region": "ap-southeast-2", "apiUrl": "https://api.example.com/dev",
        "userPoolId": "ap-southeast-2_pool", "clientId": "web", "searchUrl": "https://search.example.com"})
    return module


@pytest.mark.skipif(os.name == "nt", reason="POSIX chmod modes are not enforceable on Windows; NTFS ACLs need separate validation")
def test_private_files_are_owner_only(cli):
    cli.save_session({"idToken": "t"})
    assert stat.S_IMODE(cli.SESSION_FILE.stat().st_mode) == 0o600
    assert stat.S_IMODE(cli.HOME.stat().st_mode) == 0o700


def test_me_sends_id_token(cli, monkeypatch, capsys):
    cli.save_session({"email": "a@b.com", "idToken": "id-123", "accessToken": "acc", "refreshToken": "r"})
    sent = []

    def urlopen(request, timeout):
        sent.append(request)
        response = io.BytesIO(json.dumps({"email": "a@b.com"}).encode())
        response.status = 200
        return response

    monkeypatch.setattr(cli.urllib.request, "urlopen", urlopen)
    cli.main(["me"])

    assert sent[0].full_url == "https://api.example.com/dev/me"
    assert sent[0].get_header("Authorization") == "id-123"     # raw token for API Gateway's Cognito authorizer
    assert "HTTP 200" in capsys.readouterr().out


def test_first_signin_replaces_temporary_password(cli, monkeypatch):
    calls = []

    class ForceChangePasswordException(Exception):
        pass

    class FakeCognito:
        def __init__(self, pool_id, client_id, user_pool_region, username):
            self.id_token, self.access_token, self.refresh_token = "id", "access", "refresh"

        def authenticate(self, password):
            calls.append(("authenticate", password))
            raise ForceChangePasswordException()

        def new_password_challenge(self, password, new_password):
            calls.append(("new_password", password, new_password))

    fake = types.ModuleType("pycognito")
    fake.Cognito = FakeCognito
    fake_exceptions = types.ModuleType("pycognito.exceptions")
    fake_exceptions.ForceChangePasswordException = ForceChangePasswordException
    monkeypatch.setitem(sys.modules, "pycognito", fake)
    monkeypatch.setitem(sys.modules, "pycognito.exceptions", fake_exceptions)
    passwords = iter(["Temp#123", "NewPass123", "NewPass123"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(passwords))

    cli.main(["signin", "--email", "a@b.com"])

    assert calls == [("authenticate", "Temp#123"), ("new_password", "Temp#123", "NewPass123")]
    assert cli.load_session()["refreshToken"] == "refresh"


class Recorder:
    """Fake urlopen: records requests and answers each with the next canned body."""

    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    def __call__(self, request, timeout):
        self.sent.append(request)
        status, body = self.answers.pop(0) if self.answers else (200, {})
        response = io.BytesIO(json.dumps(body).encode())
        response.status = status
        return response


@pytest.fixture
def signed_in(cli, monkeypatch):
    cli.save_session({"email": "a@b.com", "idToken": "id-123", "accessToken": "acc", "refreshToken": "r"})

    def install(*answers):
        recorder = Recorder(*answers)
        monkeypatch.setattr(cli.urllib.request, "urlopen", recorder)
        return recorder

    return install


def test_gcp_calls_use_a_bearer_token(cli, signed_in):
    recorder = signed_in((200, {}))
    cli.main(["gcp-whoami"])
    assert recorder.sent[0].get_header("Authorization") == "Bearer id-123"


def test_upload_hashes_the_file_and_puts_it_with_the_signed_headers(cli, signed_in, tmp_path):
    import hashlib
    photo = tmp_path / "fox.jpg"
    photo.write_bytes(b"a fox photo")
    upload_answer = {"uploadUrl": "https://media.s3.amazonaws.com/images/x.jpg?sig", "fileUrl": "https://media/x.jpg",
                     "headers": {"Content-Type": "image/jpeg", "x-amz-checksum-sha256": "abc="}}
    recorder = signed_in((201, upload_answer), (200, {}))
    cli.main(["upload", str(photo), "--private"])
    init, put = recorder.sent
    assert json.loads(init.data) == {"sha256": hashlib.sha256(b"a fox photo").hexdigest(), "contentType": "image/jpeg",
                                     "size": 11, "fileName": "fox.jpg", "visibility": "private"}
    assert put.get_method() == "PUT" and put.data == b"a fox photo"
    assert put.get_header("X-amz-checksum-sha256") == "abc=" and put.get_header("Authorization") is None


def test_duplicate_upload_is_not_sent_again(cli, signed_in, tmp_path, capsys):
    photo = tmp_path / "fox.jpg"
    photo.write_bytes(b"x")
    recorder = signed_in((409, {"duplicate": True}))
    cli.main(["upload", str(photo)])
    assert len(recorder.sent) == 1 and "HTTP 409" in capsys.readouterr().out     # no PUT


@pytest.mark.parametrize("argv, method, path, body", [
    (["tags", '{"fox": 2}'], "POST", "/query/tags", {"fox": 2}),
    (["tags", '["cat"]'], "POST", "/query/tags", ["cat"]),
    (["species", "cat", "fox"], "GET", "/query/species?name=cat&name=fox", None),
    (["edit-tags", "--urls", "u1", "u2", "--tags", "fox,2", "--operation", "0"], "POST", "/tags",
     {"url": ["u1", "u2"], "tags": ["fox,2"], "operation": 0}),
    (["delete", "u1"], "POST", "/files/delete", {"urls": ["u1"]}),
    (["lost-pet", "--species", "cat", "--colour", "ginger"], "POST", "/query/lost-pet",
     {"species": "cat", "colour": "ginger", "days": 30}),
    (["subscribe", "fox", "cane toad"], "POST", "/subscriptions", {"species": ["fox", "cane toad"]}),
    (["chat", "help me find a lost ginger cat"], "POST", "/chat", {"message": "help me find a lost ginger cat"}),
])
def test_api_commands(cli, signed_in, argv, method, path, body):
    recorder = signed_in((200, {}))
    cli.main(argv)
    [request] = recorder.sent
    assert request.get_method() == method and request.full_url == f"https://api.example.com/dev{path}"
    assert (json.loads(request.data) if request.data else None) == body
