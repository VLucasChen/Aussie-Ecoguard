import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
# Make the shared Lambda layer importable, as it is under /opt/python in Lambda.
sys.path.insert(0, str(ROOT / "services" / "aws" / "common" / "python"))


@pytest.fixture(autouse=True)
def aws_env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-southeast-2")
    monkeypatch.setenv("AWS_REGION", "ap-southeast-2")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
