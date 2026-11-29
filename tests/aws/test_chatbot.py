import json
from datetime import date, datetime, timezone
from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from aws_helpers import api_event, load_function

BUCKET = "media"
NOW = datetime(2026, 10, 27, 3, 0, tzinfo=timezone.utc)          # 27 Oct, 2 pm in Melbourne


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-southeast-2"})
        table = boto3.resource("dynamodb").create_table(
            TableName="files",
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("PK", "SK", "GSI1PK", "GSI1SK")],
            GlobalSecondaryIndexes=[{"IndexName": "GSI1", "Projection": {"ProjectionType": "ALL"},
                                     "KeySchema": [{"AttributeName": "GSI1PK", "KeyType": "HASH"},
                                                   {"AttributeName": "GSI1SK", "KeyType": "RANGE"}]}],
            BillingMode="PAY_PER_REQUEST",
        )
        for name, value in {"TABLE_NAME": "files", "MEDIA_BUCKET": BUCKET, "BOT_ID": "BOT123",
                            "BOT_ALIAS_ID": "TSTALIASID", "BOT_LOCALE": "en_AU"}.items():
            monkeypatch.setenv(name, value)
        from eco_common import files, search

        def add(n, tags, created, animals=()):
            digest = f"{n:064x}"
            item = json.loads(json.dumps({
                "PK": f"FILE#{digest}", "SK": "META", "sha256": digest, "status": "READY", "fileType": "image",
                "s3Key": f"images/{digest}.jpg", "thumbnailKey": f"thumbnails/{digest}.jpg", "visibility": "public",
                "fileUrl": f"https://{BUCKET}.s3.ap-southeast-2.amazonaws.com/images/{digest}.jpg",
                "createdAt": created, "GSI1PK": "FILE", "GSI1SK": created, "animals": list(animals)}), parse_float=Decimal)
            table.put_item(Item=item)
            files.write_tags(item, tags)
            return digest

        cat = {"species": "cat", "score": 0.97, "bbox": [0.1, 0.1, 0.4, 0.4], "colour": "ginger",
               "colours": {"ginger": 0.78, "tabby": 0.11}, "breed": "domestic shorthair", "breeds": {"domestic shorthair": 0.7}}
        ids = {
            # 26 Oct in Melbourne runs from 25 Oct 13:00 to 26 Oct 13:00 UTC.
            "fox yesterday": add(1, {"fox": 2}, "2026-10-25T20:00:00+00:00"),
            "fox today": add(2, {"fox": 1}, "2026-10-26T20:00:00+00:00"),
            "fox last week": add(3, {"fox": 1}, "2026-10-20T01:00:00+00:00"),
            "ginger cat": add(4, {"cat": 1}, "2026-10-26T01:00:00+00:00", [cat]),
        }
        monkeypatch.setattr(search, "datetime", frozen_clock())
        fulfil = load_function("chatbot", "fulfil")
        monkeypatch.setattr(fulfil, "datetime", frozen_clock())
        yield {"ids": ids, "fulfil": fulfil, "chat": load_function("chatbot", "chat")}


def frozen_clock():
    return type("FrozenClock", (datetime,), {"now": staticmethod(lambda tz=None: NOW.astimezone(tz) if tz else NOW)})


def slot(value, resolved=None):
    if value is None:
        return None
    return {"value": {"originalValue": value, "interpretedValue": value, "resolvedValues": resolved or []}}


def lex_event(intent, transcript=None, **slots):
    event = {"sessionState": {"intent": {"name": intent, "state": "ReadyForFulfillment",
                                         "slots": {k: slot(*v) if isinstance(v, tuple) else slot(v)
                                                   for k, v in slots.items()}},
                              "sessionAttributes": {"other": "kept"}}}
    if transcript is not None:
        event["inputTranscript"] = transcript
    return event


def fulfil(env, intent, transcript=None, **slots):
    response = env["fulfil"].handler(lex_event(intent, transcript, **slots), None)
    state = response["sessionState"]
    assert state["dialogAction"] == {"type": "Close"} and state["intent"]["state"] == "Fulfilled"
    assert state["sessionAttributes"]["other"] == "kept"
    [message] = response["messages"]
    assert len(message["content"]) <= 1000
    found = [r["sha256"] for r in json.loads(state["sessionAttributes"]["results"])]
    names = {v: k for k, v in env["ids"].items()}
    return message["content"], [names[s] for s in found]


# ------------------------------------------------------------------ fulfilment
def test_foxes_spotted_yesterday(env):
    text, found = fulfil(env, "FindSightings", species=("foxes", ["fox"]), date="2026-10-26", count=None)
    assert found == ["fox yesterday"]
    assert text.startswith("I found 1 file with foxes from 26 Oct 2026:")
    assert f"images/{env['ids']['fox yesterday']}.jpg" in text and "(2 fox)" in text


def test_minimum_count_and_no_date(env):
    _, found = fulfil(env, "FindSightings", species=("fox", ["fox"]), date=None, count="2")
    assert found == ["fox yesterday"]
    _, found = fulfil(env, "FindSightings", species=("fox", ["fox"]), date=None, count=None)
    assert found == ["fox today", "fox yesterday", "fox last week"]          # newest first


@pytest.mark.parametrize("value, expected", [
    ("2026-10-26", (date(2026, 10, 26), date(2026, 10, 26))),
    ("2026-W43", (date(2026, 10, 19), date(2026, 10, 25))),
    ("2026-W43-WE", (date(2026, 10, 24), date(2026, 10, 25))),
    ("2026-10", (date(2026, 10, 1), date(2026, 10, 31))),
    ("2026-02", (date(2026, 2, 1), date(2026, 2, 28))),
    ("2026", (date(2026, 1, 1), date(2026, 12, 31))),
    ("2026-11-02", (date(2026, 10, 26), date(2026, 10, 26))),     # "on Monday" placed in the future -> last Monday
    ("XXXX-10-26", (date(2026, 10, 26), date(2026, 10, 26))),     # a date without a year
    ("2026-12-25", (date(2025, 12, 25), date(2025, 12, 25))),     # further ahead than a week -> last year's
    ("XXXX-10", (date(2026, 10, 1), date(2026, 10, 31))),
    ("XXXX-12", (date(2025, 12, 1), date(2025, 12, 31))),
])
def test_lex_dates_become_local_day_ranges(env, value, expected):
    assert env["fulfil"].date_window(value)[:2] == expected


def test_no_date_says_every_date_was_searched(env):
    text, found = fulfil(env, "FindSightings", species=("fox", ["fox"]), date=None)
    assert len(found) == 3 and text.startswith("I found 3 files with foxes across all dates:")


# Times typed by the user (the clock is Tuesday 27 Oct 2026, 2 pm in Melbourne).
def test_today_and_yesterday_is_one_range(env):
    text, found = fulfil(env, "FindSightings", "show me foxes from today and yesterday", species=("foxes", ["fox"]))
    assert found == ["fox today", "fox yesterday"] and "from 26 Oct to 27 Oct 2026" in text


@pytest.mark.parametrize("phrase, expected", [
    ("this week", ["fox today", "fox yesterday"]),                        # Monday 26 Oct to today
    ("last week", ["fox last week"]),
    ("this month", ["fox today", "fox yesterday", "fox last week"]),
])
def test_named_periods(env, phrase, expected):
    text, found = fulfil(env, "FindSightings", f"show me foxes from {phrase}", species=("foxes", ["fox"]))
    assert found == expected


@pytest.mark.parametrize("sentence", ["foxes on 26th October", "foxes on October 26", "foxes on 26 Oct 2026",
                                      "foxes on 26/10", "foxes on the 26th of october"])
def test_exact_dates(env, sentence):
    # Lex may also put the 26 in the count slot; a number that is part of the date is not a count.
    text, found = fulfil(env, "FindSightings", sentence, species=("foxes", ["fox"]), count="26")
    assert found == ["fox yesterday"] and "from 26 Oct 2026" in text


def test_a_date_without_a_year_is_never_in_the_future(env):
    text, found = fulfil(env, "FindSightings", "foxes on 29th October", species=("foxes", ["fox"]))
    assert found == [] and "from 29 Oct 2025" in text


def test_hours_ago(env):
    text, found = fulfil(env, "FindSightings", "show me foxes taken 24 hours ago", species=("foxes", ["fox"]),
                         count="24")
    assert found == ["fox today"] and "in the last 24 hours" in text


@pytest.mark.parametrize("sentence, label", [
    ("cats seen in the past hour", "the last hour"), ("foxes from the past few hours", "the last 3 hours"),
    ("foxes from the last couple of days", "the last 2 days"), ("foxes seen a day ago", "the last day"),
])
def test_other_recent_times(env, sentence, label):
    found, _ = env["fulfil"].transcript_window(sentence)
    assert found["recent"] and found["label"] == label


def test_a_count_and_a_time_together(env):
    _, found = fulfil(env, "FindSightings", "show me at least 2 foxes from the last 2 days",
                      species=("foxes", ["fox"]), count="2")
    assert found == ["fox yesterday"]


def test_the_typed_time_wins_over_the_date_slot(env):
    _, found = fulfil(env, "FindSightings", "foxes from today and yesterday", species=("foxes", ["fox"]),
                      date="2026-10-27")
    assert found == ["fox today", "fox yesterday"]


# Everything uploaded at a time, whatever the species.
def test_all_animals_uploaded_on_a_day(env):
    text, found = fulfil(env, "FindUploads", "show me all animals uploaded on October 26")
    assert found == ["ginger cat", "fox yesterday"]                       # newest first
    assert text.startswith("2 files were uploaded from 26 Oct 2026:") and "(1 cat)" in text


def test_all_uploads_from_the_date_slot(env):
    _, found = fulfil(env, "FindUploads", "show me all uploads from yesterday", date="2026-10-26")
    assert found == ["ginger cat", "fox yesterday"]


def test_all_uploads_without_a_time_lists_the_last_week(env):
    text, found = fulfil(env, "FindUploads", "show me all animals")
    assert found == ["fox today", "ginger cat", "fox yesterday"] and "in the last 7 days" in text


def test_nothing_uploaded(env):
    text, found = fulfil(env, "FindUploads", "what was uploaded on 1 October")
    assert found == [] and text == "Nothing was uploaded from 1 Oct 2026."


def test_uploads_hide_other_users_private_files(env):
    from eco_common.files import table
    digest = env["ids"]["ginger cat"]
    table().update_item(Key={"PK": f"FILE#{digest}", "SK": "META"},
                        UpdateExpression="SET visibility = :private, ownerSub = :owner",
                        ExpressionAttributeValues={":private": "private", ":owner": "someone-else"})
    event = lex_event("FindUploads", "show me all animals uploaded on October 26")
    event["sessionId"] = "user-123"
    content = env["fulfil"].handler(event, None)["messages"][0]["content"]
    assert digest not in content and content.startswith("1 file was uploaded")
    event["sessionId"] = "someone-else"
    assert digest in env["fulfil"].handler(event, None)["messages"][0]["content"]


def test_unknown_date_searches_everything_and_says_so(env):
    text, found = fulfil(env, "FindSightings", species=("fox", ["fox"]), date="XXXX-12-25")
    assert len(found) == 3 and "did not understand the date" in text


def test_nothing_found(env):
    text, found = fulfil(env, "FindSightings", species=("toads", ["cane toad"]), date="2026-10-26")
    assert found == [] and text == "I found no photos or videos of cane toads from 26 Oct 2026."


def test_help_me_find_a_lost_ginger_cat(env):
    text, found = fulfil(env, "FindLostPet", petSpecies=("cat", ["cat"]), colour=("orange", ["ginger"]), breed=None)
    assert found == ["ginger cat"]
    assert text.startswith("I found 1 recent public sighting that could be your ginger cat:")
    assert "ginger domestic shorthair, seen 26 Oct, match 78%" in text


def test_lost_pet_needs_some_description(env):
    text, found = fulfil(env, "FindLostPet", petSpecies=None, colour=None, breed=None)
    assert found == [] and "Tell me about your pet" in text


def test_no_lost_pet_match_suggests_alerts(env):
    text, found = fulfil(env, "FindLostPet", petSpecies=("dog", ["dog"]), colour=("black", ["black"]))
    assert found == [] and "no public sightings of a black dog" in text


def test_fallback_explains_the_bot(env):
    text, found = fulfil(env, "FallbackIntent")
    assert found == [] and "show me all photos of foxes spotted yesterday" in text


def test_long_answers_fit_one_lex_message(env):
    lines = [f"image (1 fox) https://example.com/{'x' * 100}/{n}" for n in range(10)]
    text = env["fulfil"].listing("I found 10 files:", lines, 25)
    assert len(text) <= 1000 and text.endswith("more (open them in the results panel).")


# ------------------------------------------------------------------ POST /chat
class FakeLex:
    def __init__(self, response):
        self.response, self.calls = response, []

    def recognize_text(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def chat(env, monkeypatch, body, lex_response):
    fake = FakeLex(lex_response)
    monkeypatch.setattr(env["chat"], "lex", fake)
    event = api_event(body, {"sub": "user-123"})
    response = env["chat"].handler(event, None)
    return response["statusCode"], json.loads(response["body"]), fake.calls


def test_chat_returns_the_bot_reply_and_signed_links(env, monkeypatch):
    lex_response = env["fulfil"].handler(lex_event("FindSightings", species=("foxes", ["fox"]), date="2026-10-26"), None)
    lex_response["sessionState"]["intent"]["slots"]["species"]["value"]["resolvedValues"] = ["fox"]
    status, body, calls = chat(env, monkeypatch, {"message": "Show me all photos of foxes spotted yesterday"}, lex_response)
    assert status == 200
    [call] = calls
    assert call["sessionId"] == "user-123" and call["botId"] == "BOT123" and call["localeId"] == "en_AU"
    assert call["requestAttributes"] == {"x-amz-lex:time-zone": "Australia/Melbourne"}
    assert body["intent"] == "FindSightings" and body["state"] == "Fulfilled"
    assert body["slots"] == {"species": "fox", "date": "2026-10-26"}
    [file] = body["files"]
    assert file["sha256"] == env["ids"]["fox yesterday"] and "X-Amz-Signature" in file["previewUrl"]
    assert body["messages"][0].startswith("I found 1 file")


def test_chat_returns_files_for_all_uploads(env, monkeypatch):
    lex_response = env["fulfil"].handler(lex_event("FindUploads", "show me all animals uploaded on October 26"), None)
    status, body, _ = chat(env, monkeypatch, {"message": "show me all animals uploaded on October 26"}, lex_response)
    assert status == 200 and len(body["files"]) == 2


def test_chat_shows_no_files_while_the_bot_is_still_asking(env, monkeypatch):
    asking = {"messages": [{"contentType": "PlainText", "content": "Which animal are you looking for?"}],
              "sessionState": {"intent": {"name": "FindSightings", "state": "InProgress", "slots": {}},
                               "sessionAttributes": {"results": json.dumps([{"sha256": env["ids"]["fox today"]}])}}}
    status, body, _ = chat(env, monkeypatch, {"message": "show me photos"}, asking)
    assert status == 200 and body["files"] == [] and body["messages"] == ["Which animal are you looking for?"]


@pytest.mark.parametrize("body", [{}, {"message": ""}, {"message": "x" * 1025}, "not json"])
def test_chat_rejects_bad_messages(env, monkeypatch, body):
    assert chat(env, monkeypatch, body, {})[0] == 400


# ------------------------------------------------------------------ security: Lex response isolation
def test_chat_does_not_sign_private_other_users_files(env, monkeypatch):
    from eco_common.files import table
    digest = env["ids"]["fox yesterday"]
    table().update_item(Key={"PK": f"FILE#{digest}", "SK": "META"},
                        UpdateExpression="SET visibility = :private, ownerSub = :owner",
                        ExpressionAttributeValues={":private": "private", ":owner": "someone-else"})
    # Even if a stale/forged Lex session contains this SHA, Chat Lambda must not
    # hand another user an S3 signed URL.
    session = {"sessionAttributes": {"results": json.dumps([{"sha256": digest}])}}
    assert env["chat"].result_files(session, "user-123") == []
    allowed = env["chat"].result_files(session, "someone-else")
    assert len(allowed) == 1 and "X-Amz-Signature" in allowed[0]["fileSignedUrl"]


def test_lex_sighting_text_omits_private_other_users_urls(env):
    from eco_common.files import table
    digest = env["ids"]["fox yesterday"]
    table().update_item(Key={"PK": f"FILE#{digest}", "SK": "META"},
                        UpdateExpression="SET visibility = :private, ownerSub = :owner",
                        ExpressionAttributeValues={":private": "private", ":owner": "someone-else"})
    event = lex_event("FindSightings", species=("foxes", ["fox"]), date="2026-10-26")
    event["sessionId"] = "user-123"
    response = env["fulfil"].handler(event, None)
    assert digest not in response["messages"][0]["content"]
    assert "no photos or videos" in response["messages"][0]["content"]
    assert json.loads(response["sessionState"]["sessionAttributes"]["results"]) == []
    event["sessionId"] = "someone-else"
    response = env["fulfil"].handler(event, None)
    assert digest in response["messages"][0]["content"]


# ------------------------------------------------------------------ bot definition
def bot_intents():
    """The Lex bot's intents as written in the SAM template (CloudFormation tags ignored)."""
    import pathlib
    import yaml

    class Loader(yaml.SafeLoader):
        pass
    Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    template = yaml.load((pathlib.Path(__file__).parents[2] / "infra/aws/template.yaml").read_text(), Loader=Loader)
    [locale] = template["Resources"]["ChatBot"]["Properties"]["BotLocales"]
    return {intent["Name"]: [u["Utterance"] for u in intent.get("SampleUtterances", [])] for intent in locale["Intents"]}


def date_heard(utterances, sentence):
    """The text Lex would put in the date slot for this sentence, if any utterance matches it with a date."""
    import re
    # Like Lex, read {species} as one of the species names; other slots take any words.
    names = "|".join(["foxes", "feral pigs", "cane toads", "rabbits"])
    for utterance in utterances:
        pattern = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>.+?)", re.escape(utterance))
        pattern = pattern.replace("(?P<species>.+?)", f"(?P<species>{names})")
        match = re.fullmatch(pattern, sentence, re.IGNORECASE)
        if match and "date" in match.groupdict():
            yield match["date"]


@pytest.mark.parametrize("sentence, date_text", [
    ("Show photos of foxes from yesterday", "yesterday"),             # the web UI's example
    ("Show me all photos of foxes spotted yesterday", "yesterday"),   # the spec's example
    ("Show me photos of foxes from last week", "last week"),
    ("Show me all photos of feral pigs yesterday", "yesterday"),
    ("Find cane toads from yesterday", "yesterday"),
    ("foxes on 29 October", "29 October"),
    ("Were any rabbits seen on Monday", "Monday"),
])
def test_dates_in_common_phrasings_reach_the_date_slot(sentence, date_text):
    assert date_text in set(date_heard(bot_intents()["FindSightings"], sentence))


@pytest.mark.parametrize("sentence, date_text", [
    ("Show me all animals uploaded on October 31", "October 31"),
    ("Show me everything uploaded yesterday", "yesterday"),
    ("What was uploaded on 29 October", "29 October"),
])
def test_uploads_by_date_need_no_species(sentence, date_text):
    assert date_text in set(date_heard(bot_intents()["FindUploads"], sentence))


def test_sample_utterances_are_unique_across_intents():
    utterances = [u.lower() for intent in bot_intents().values() for u in intent]
    assert len(utterances) == len(set(utterances))      # Lex refuses to build a bot with duplicates
