import json

import boto3
import pytest
from boto3.dynamodb.types import TypeSerializer
from moto import mock_aws

from aws_helpers import api_event, load_function

SHA = "a" * 64
USER = {"sub": "user-1", "email": "Ranger@Example.com", "email_verified": "true"}
serializer = TypeSerializer()


def image(**attributes):
    return {k: serializer.serialize(v) for k, v in attributes.items()}


def file_item(tags, **extra):
    item = {"PK": f"FILE#{SHA}", "SK": "META", "sha256": SHA, "fileType": "image", "visibility": "public",
            "fileUrl": f"https://media.s3.ap-southeast-2.amazonaws.com/images/{SHA}.jpg",
            "s3Key": f"images/{SHA}.jpg", "thumbnailKey": f"thumbnails/{SHA}.jpg"}
    if tags is not None:
        item["tags"] = tags
    item.update(extra)
    return item


def stream_event(old, new, name="MODIFY"):
    data = {}
    if old is not None:
        data["OldImage"] = image(**old)
    if new is not None:
        data["NewImage"] = image(**new)
    return {"Records": [{"eventName": name, "dynamodb": data}]}


@pytest.fixture
def topic(monkeypatch):
    with mock_aws():
        sns, sqs = boto3.client("sns"), boto3.client("sqs")
        arn = sns.create_topic(Name="alerts")["TopicArn"]
        queues = {}
        for species in ("fox", "cat"):
            url = sqs.create_queue(QueueName=f"{species}-watcher")["QueueUrl"]
            queue_arn = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
            sns.subscribe(TopicArn=arn, Protocol="sqs", Endpoint=queue_arn,
                          Attributes={"FilterPolicy": json.dumps({"species": [species]})})
            queues[species] = url
        monkeypatch.setenv("TOPIC_ARN", arn)
        monkeypatch.setenv("MEDIA_BUCKET", "media")

        def received(species):
            messages = sqs.receive_message(QueueUrl=queues[species], MaxNumberOfMessages=10).get("Messages", [])
            return [json.loads(m["Body"]) for m in messages]

        yield load_function("notifier"), received


# ------------------------------------------------------------------ notifier
def test_new_species_alerts_only_its_subscribers(topic):
    notifier, received = topic
    result = notifier.handler(stream_event(file_item(None), file_item({"fox": 2, "rabbit": 1})), None)

    assert result == {"published": 1}
    [message] = received("fox")
    assert message["Subject"] == "Aussie EcoGuard: fox, rabbit spotted"
    assert "  - fox: 2" in message["Message"] and "Preview (valid for 1 hour): https://" in message["Message"]
    assert json.loads(message["MessageAttributes"]["species"]["Value"]) == ["fox", "rabbit"]
    assert received("cat") == []


def test_private_media_never_sends_sns_links(topic):
    """A signed S3 preview URL must not leak a private upload by SNS email."""
    notifier, received = topic
    private = file_item({"cat": 1}, visibility="private", ownerSub="user-1")
    assert notifier.handler(stream_event(file_item(None), private), None) == {"published": 0}
    assert received("cat") == []
    assert received("fox") == []


def test_legacy_unknown_visibility_fails_closed_for_sns(topic):
    notifier, received = topic
    legacy = file_item({"fox": 2})
    legacy.pop("visibility")
    assert notifier.handler(stream_event(None, legacy, "INSERT"), None) == {"published": 0}
    assert received("fox") == []


def test_private_to_public_new_tag_can_alert(topic):
    notifier, received = topic
    old = file_item({"cat": 1}, visibility="private")
    current = file_item({"cat": 2}, visibility="public")
    assert notifier.handler(stream_event(old, current), None) == {"published": 1}
    assert len(received("cat")) == 1


def test_count_change_is_an_update_alert(topic):
    notifier, received = topic
    notifier.handler(stream_event(file_item({"fox": 1, "cat": 1}), file_item({"fox": 3, "cat": 1})), None)
    [message] = received("fox")
    assert message["Subject"] == "Aussie EcoGuard: fox updated"
    assert received("cat") == []          # the cat count did not change


@pytest.mark.parametrize("old, new", [
    (file_item({"fox": 2}), file_item({"fox": 2}, thumbnailUrl="https://x/thumb.jpg")),   # unrelated change
    (file_item({"fox": 2, "cat": 1}), file_item({"cat": 1})),                               # removal only
    (file_item(None), file_item(None)),                                                     # no tags yet
])
def test_no_alert_without_new_or_changed_species(topic, old, new):
    notifier, received = topic
    assert notifier.handler(stream_event(old, new), None) == {"published": 0}
    assert received("fox") == [] and received("cat") == []


def test_ignores_index_items_subscriptions_and_deletes(topic):
    notifier, _ = topic
    tag_index = {"PK": "TAG#fox", "SK": f"0002#{SHA}", "tags": {"fox": 2}}
    subscription = {"PK": "USER#u", "SK": "SUBSCRIPTION", "species": ["fox"]}
    events = [stream_event(None, tag_index, "INSERT"), stream_event(None, subscription, "INSERT"),
              stream_event(file_item({"fox": 2}), None, "REMOVE")]
    assert [notifier.handler(e, None) for e in events] == [{"published": 0}] * 3


def test_video_alert_links_the_video(topic):
    notifier, received = topic
    video = file_item({"fox": 1}, fileType="video", s3Key=f"videos/{SHA}.mp4")
    notifier.handler(stream_event(file_item(None, fileType="video"), video), None)
    [message] = received("fox")
    assert f"/videos/{SHA}.mp4" in message["Message"] and "A new video" in message["Message"]


# ------------------------------------------------------------------ subscriptions API
@pytest.fixture
def subscriptions(monkeypatch):
    with mock_aws():
        arn = boto3.client("sns").create_topic(Name="alerts")["TopicArn"]
        boto3.resource("dynamodb").create_table(
            TableName="files",
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"},
                                  {"AttributeName": "SK", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setenv("TOPIC_ARN", arn)
        monkeypatch.setenv("TABLE_NAME", "files")
        yield load_function("subscriptions"), boto3.client("sns"), arn


def call(module, method, body=None, claims=USER):
    event = api_event(body if body is not None else "", claims)
    event["httpMethod"] = method
    response = module.handler(event, None)
    return response["statusCode"], json.loads(response["body"])


def email_subscriptions(sns, arn):
    return [s for s in sns.list_subscriptions_by_topic(TopicArn=arn)["Subscriptions"] if s["Protocol"] == "email"]


def test_subscribes_own_email_with_species_filter(subscriptions):
    module, sns, arn = subscriptions
    status, body = call(module, "POST", {"species": ["Fox", "cane toad", "fox"]})

    assert status == 200 and body["species"] == ["cane toad", "fox"] and body["email"] == "ranger@example.com"
    [subscription] = email_subscriptions(sns, arn)
    assert subscription["Endpoint"] == "ranger@example.com"
    if subscription["SubscriptionArn"] != "PendingConfirmation":
        policy = sns.get_subscription_attributes(SubscriptionArn=subscription["SubscriptionArn"])["Attributes"]["FilterPolicy"]
        assert json.loads(policy) == {"species": ["cane toad", "fox"]}
    assert call(module, "GET")[1]["species"] == ["cane toad", "fox"]


def test_changing_species_updates_the_filter(subscriptions, monkeypatch):
    module, sns, arn = subscriptions
    call(module, "POST", {"species": ["fox"]})
    [subscription] = email_subscriptions(sns, arn)
    monkeypatch.setattr(module, "find_subscription", lambda email: subscription["SubscriptionArn"])

    status, body = call(module, "POST", {"species": ["cat"]})
    assert status == 200 and body["status"] == "confirmed"
    policy = sns.get_subscription_attributes(SubscriptionArn=subscription["SubscriptionArn"])["Attributes"]["FilterPolicy"]
    assert json.loads(policy) == {"species": ["cat"]}


def test_pending_subscription_cannot_change_species(subscriptions, monkeypatch):
    module, _, _ = subscriptions
    call(module, "POST", {"species": ["fox"]})
    monkeypatch.setattr(module, "find_subscription", lambda email: module.PENDING)
    assert call(module, "POST", {"species": ["cat"]})[0] == 409
    assert call(module, "POST", {"species": ["fox"]})[0] == 200     # same species: resend confirmation


def test_empty_list_unsubscribes(subscriptions, monkeypatch):
    module, sns, arn = subscriptions
    call(module, "POST", {"species": ["fox"]})
    [subscription] = email_subscriptions(sns, arn)
    monkeypatch.setattr(module, "find_subscription", lambda email: subscription["SubscriptionArn"])

    status, body = call(module, "POST", {"species": []})
    assert status == 200 and body["status"] == "unsubscribed"
    assert email_subscriptions(sns, arn) == []


class DeletedListing:
    """An SNS client whose listing still shows an unsubscribed address, as SNS does for a while: its
    "ARN" is the text "Deleted". Everything else is the real (mocked) client."""
    def __init__(self, real):
        self.real, self.subscribed, self.unsubscribed = real, [], []

    def get_paginator(self, name):
        listing = [{"Subscriptions": [{"Protocol": "email", "Endpoint": "ranger@example.com", "SubscriptionArn": "Deleted"}]}]
        return type("Pages", (), {"paginate": lambda self, **kw: iter(listing)})()

    def subscribe(self, **kwargs):
        self.subscribed.append(kwargs)
        return self.real.subscribe(**kwargs)

    def unsubscribe(self, **kwargs):
        self.unsubscribed.append(kwargs)

    def __getattr__(self, name):
        return getattr(self.real, name)


def test_an_unsubscribed_address_counts_as_not_subscribed(subscriptions):
    module, sns, _ = subscriptions
    module.sns = DeletedListing(sns)
    assert module.find_subscription("ranger@example.com") is None
    call(module, "POST", {"species": ["fox"]})
    module.sns.subscribed.clear()
    status, body = call(module, "GET")
    assert status == 200 and body["status"] == "none"             # was reported as "confirmed"


def test_loading_after_unsubscribing_through_the_mail_link_shows_no_species(subscriptions):
    module, sns, _ = subscriptions
    call(module, "POST", {"species": ["fox"]})                     # our record now says "fox"
    module.sns = DeletedListing(sns)                               # the address then used the unsubscribe link
    status, body = call(module, "GET")
    assert status == 200 and body["status"] == "none" and body["species"] == []


def test_a_pending_subscription_still_shows_its_species(subscriptions, monkeypatch):
    module, _, _ = subscriptions
    call(module, "POST", {"species": ["fox"]})
    monkeypatch.setattr(module, "find_subscription", lambda email: module.PENDING)
    body = call(module, "GET")[1]
    assert body["status"] == "pendingConfirmation" and body["species"] == ["fox"]


def test_saving_over_an_unsubscribed_address_subscribes_again(subscriptions):
    module, sns, _ = subscriptions
    module.sns = DeletedListing(sns)
    status, body = call(module, "POST", {"species": ["fox"]})      # used to crash in SetSubscriptionAttributes
    assert status == 200 and body["status"] == "pendingConfirmation"
    assert len(module.sns.subscribed) == 1 and module.sns.subscribed[0]["Endpoint"] == "ranger@example.com"


def test_clearing_the_species_of_an_unsubscribed_address_skips_sns(subscriptions):
    module, sns, _ = subscriptions
    call(module, "POST", {"species": ["fox"]})
    module.sns = DeletedListing(sns)
    status, body = call(module, "POST", {"species": []})
    assert status == 200 and body["status"] == "unsubscribed" and module.sns.unsubscribed == []
    assert call(module, "GET")[1]["species"] == []


def test_an_sns_failure_is_reported_instead_of_crashing(subscriptions, monkeypatch):
    module, _, _ = subscriptions
    error = module.ClientError({"Error": {"Code": "InvalidParameter", "Message": "nope"}}, "Subscribe")
    monkeypatch.setattr(module.sns, "subscribe", lambda **kw: (_ for _ in ()).throw(error))
    status, body = call(module, "POST", {"species": ["fox"]})
    assert status == 502 and "try again" in body["message"].lower()


@pytest.mark.parametrize("claims, body, expected", [
    ({"sub": "u", "email": "a@b.com", "email_verified": "false"}, {"species": ["fox"]}, 403),
    (USER, {"species": "fox"}, 400),
    (USER, {"species": [f"s{i}" for i in range(21)]}, 400),
    (USER, {"species": ["!!"]}, 400),
    (USER, {"species": ["fox", "2"]}, 400),                  # a valid name next to an invalid one used to crash the function
    (USER, {"species": ["cat", "\u732b", "fox"]}, 400),
])
def test_invalid_subscription_requests(subscriptions, claims, body, expected):
    module, _, _ = subscriptions
    assert call(module, "POST", body, claims=claims)[0] == expected
