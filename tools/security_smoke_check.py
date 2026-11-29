"""Dependency-light security checks without AWS network calls.

Run from project root: python tools/security_smoke_check.py
These complement (not replace) tests/aws/ with Moto.
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/aws/common/python"))
os.environ.setdefault("AWS_DEFAULT_REGION", "ap-southeast-2")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("MEDIA_BUCKET", "media")
os.environ.setdefault("TABLE_NAME", "test-files")

from eco_common.files import can_view_file  # noqa: E402


def load(rel, module_name):
    spec = importlib.util.spec_from_file_location(module_name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check():
    private = {"sha256": "a" * 64, "visibility": "private", "ownerSub": "userA", "createdAt": "2026-10-29"}
    public = {"sha256": "b" * 64, "visibility": "public", "ownerSub": "userA", "createdAt": "2026-10-28"}
    legacy = {"sha256": "c" * 64, "ownerSub": "userA"}
    assert can_view_file(private, "userA")
    assert not can_view_file(private, "userB")
    assert can_view_file(public, "userB")
    assert not can_view_file(legacy, "userB")
    assert can_view_file(legacy, "userA")
    assert not can_view_file(private, None)

    query = load("services/aws/query/app.py", "sec_test_query")
    # Fake backend data and an explicit signed-link function, assert the latter
    # is never called for private records belonging to other users.
    issued = []
    query.files_with_tags = lambda _: {private["sha256"], public["sha256"]}
    query.get_files = lambda _: [private, public]
    query.describe_file = lambda client, item: issued.append(item["sha256"]) or {"sha256": item["sha256"], "signed": True}
    assert [x["sha256"] for x in query.matching_files({"cat": 1}, "userB")] == [public["sha256"]]
    assert issued == [public["sha256"]]
    issued.clear()
    assert [x["sha256"] for x in query.matching_files({"cat": 1}, "userA")] == [private["sha256"], public["sha256"]]
    assert issued == [private["sha256"], public["sha256"]]
    response = query.handler({"httpMethod": "POST", "resource": "/query/tags", "body": '{"cat":1}'}, None)
    assert response["statusCode"] == 401

    chat = load("services/aws/chatbot/chat.py", "sec_test_chat")
    chat.get_files = lambda _: [private, public]
    chat.describe_file = lambda client, item: issued.append(item["sha256"]) or {"sha256": item["sha256"], "signed": True}
    session = {"sessionAttributes": {"results": json.dumps([{"sha256": private["sha256"]}, {"sha256": public["sha256"]}])}}
    issued.clear()
    assert [r["sha256"] for r in chat.result_files(session, "userB")] == [public["sha256"]]
    assert issued == [public["sha256"]]
    assert chat.result_files({"sessionAttributes": {"results": "not-json"}}, "userB") == []
    print("PASS: private/public/legacy access policy, tag-query links, chatbot links, missing auth")


if __name__ == "__main__":
    check()
