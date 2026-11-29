"""Helpers imported by the AWS tests (kept out of conftest.py, whose module name is not unique)."""
import importlib.util
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]


def load_function(name, module="app"):
    """Import services/aws/<name>/<module>.py under a unique module name (most functions use app.py)."""
    path = ROOT / "services" / "aws" / name / f"{module}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_{module}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def api_event(body, claims=None):
    """Minimal API Gateway REST proxy event."""
    event = {"body": body if isinstance(body, str) else json.dumps(body), "requestContext": {}}
    if claims is not None:
        event["requestContext"]["authorizer"] = {"claims": claims}
    return event
