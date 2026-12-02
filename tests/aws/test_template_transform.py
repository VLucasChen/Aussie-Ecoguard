"""The SAM template must translate to CloudFormation.

cfn-lint checks the template, but some SAM-only rules (for example the `Type` an event invoke destination needs) only
fail when SAM translates it, which otherwise happens at deploy time. This runs the same translation offline.
"""
import json
import pathlib

import pytest

samtranslator = pytest.importorskip("samtranslator")
from cfnlint.decode import decode_str  # noqa: E402
from samtranslator.translator.transform import transform  # noqa: E402

TEMPLATE = pathlib.Path(__file__).resolve().parents[2] / "infra" / "aws" / "template.yaml"
ASYNC_FUNCTIONS = ["ThumbnailFunction", "VideoFramesFunction", "TaggerFunction"]


class NoManagedPolicies:
    def load(self):
        return {}


@pytest.fixture(scope="module")
def resources(monkeypatch_module):
    template, matches = decode_str(TEMPLATE.read_text())
    assert not matches, matches
    for resource in template["Resources"].values():            # local code paths are uploaded by "sam deploy"
        props = resource.get("Properties", {})
        for key in ("CodeUri", "ContentUri"):
            if key in props:
                props[key] = "s3://bucket/code.zip"
    return transform(template, {}, NoManagedPolicies())["Resources"]


@pytest.fixture(scope="module")
def monkeypatch_module():
    patch = pytest.MonkeyPatch()
    patch.setenv("AWS_DEFAULT_REGION", "ap-southeast-2")
    yield patch
    patch.undo()


def test_async_functions_keep_failed_events(resources):
    for name in ASYNC_FUNCTIONS:
        config = resources[f"{name}EventInvokeConfig"]["Properties"]
        assert config["DestinationConfig"]["OnFailure"]["Destination"] == {"Fn::GetAtt": ["FailedEventsQueue", "Arn"]}


def test_stream_failures_are_kept(resources):
    mapping = resources["NotifierStreamMapping"]["Properties"]
    assert mapping["DestinationConfig"]["OnFailure"]["Destination"] == {"Fn::GetAtt": ["FailedEventsQueue", "Arn"]}


def test_queue_permission_is_scoped_to_the_queue(resources):
    for name in ASYNC_FUNCTIONS + ["NotifierFunction"]:
        statements = [s for p in resources[f"{name}Role"]["Properties"]["Policies"]
                      for s in p["PolicyDocument"]["Statement"] if "sqs:SendMessage" in json.dumps(s)]
        assert statements, name
        assert all(s["Resource"] == {"Fn::GetAtt": ["FailedEventsQueue", "Arn"]} for s in statements), name


def test_alarms_and_backups(resources):
    alarms = {k for k, v in resources.items() if v["Type"] == "AWS::CloudWatch::Alarm"}
    assert {"FailedEventsAlarm", "TaggerErrorsAlarm", "ApiServerErrorsAlarm"} <= alarms
    table = resources["FilesTable"]["Properties"]
    assert table["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"] is True
    log_groups = [v for v in resources.values() if v["Type"] == "AWS::Logs::LogGroup"]
    assert len(log_groups) == sum(1 for v in resources.values() if v["Type"] == "AWS::Lambda::Function")
