"""Lex V2 fulfilment: answer the chatbot's intents with the same searches as the REST API.

FindSightings  "Show me all photos of foxes spotted yesterday", "find at least 2 feral pigs"
               slots: species (required), date (AMAZON.Date), count (AMAZON.Number)
FindUploads    "Show me all animals uploaded on October 31": every file in a time window,
               whatever the species; slot: date (AMAZON.Date)
FindLostPet    "Help me find a lost ginger cat", "I lost my black labrador"
               slots: petSpecies, colour, breed (all optional)
FallbackIntent anything else: say what the bot can do

AMAZON.Date holds one day, week, month or year, so the time is read from what the user typed
first (inputTranscript): ranges such as "today and yesterday", "this week", "the last 24 hours"
and dates without a year ("29th October"). The date slot is the fallback.

The reply lists the matching files' URLs. The file IDs also go into the session
attribute "results", from which POST /chat builds signed links for the web UI.
"""
import json
import re
from datetime import date, datetime, timedelta

from eco_common.files import normalise_tag
from eco_common.search import day_range, find_lost_pets, iso, local_zone, sightings, uploads_between

MAX_RESULTS = 10
MAX_MESSAGE = 950            # Lex allows 1000 characters per message
LOST_PET_DAYS = 30
UPLOAD_DAYS = 7              # FindUploads without a time: the last week
PLURALS = {"fox": "foxes", "feral pig": "feral pigs", "cane toad": "cane toads", "cat": "cats", "dog": "dogs",
           "rabbit": "rabbits"}
HELP = ('I can find sightings, e.g. "show me all photos of foxes spotted yesterday" or '
        '"find photos with at least 2 feral pigs", and help find lost pets, e.g. '
        '"help me find a lost ginger cat". I can also list everything uploaded at a time, e.g. '
        '"show me all animals uploaded yesterday".')


# ------------------------------------------------------------------ slots
def slot_value(slots, name):
    """The resolved value of a slot (synonyms -> canonical value), or None."""
    value = ((slots or {}).get(name) or {}).get("value") or {}
    resolved = value.get("resolvedValues") or []
    text = resolved[0] if resolved else value.get("interpretedValue") or value.get("originalValue")
    return str(text).strip().lower() if text else None


def today():
    return datetime.now(local_zone()).date()


def formatted_date(value, include_year=False):
    """Format a date without platform-specific strftime flags (Windows + Linux)."""
    return f"{value.day} {value:%b %Y}" if include_year else f"{value.day} {value:%b}"


def year_back(day):
    """The same day a year earlier (28 Feb for 29 Feb)."""
    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return day.replace(year=day.year - 1, day=28)


def last_of_month(first):
    return (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def date_window(text):
    """AMAZON.Date value -> (first day, last day, label), or None if it cannot be used.

    Lex gives "2026-10-26" for "yesterday", "2026-W43" for "last week", "2026-W43-WE" for
    a weekend, "2026-10" for a month and "2026" for a year, with XXXX for a year it was not
    told. Sightings are never in the future: a weekday Lex placed in the coming week ("on
    Monday") is taken as the one just past, and any other future date as last year's.
    """
    if not text:
        return None
    full = re.fullmatch(r"(\d{4}|XXXX)-(\d{2})-(\d{2})", text)
    if full:
        try:
            day = date(today().year if full.group(1) == "XXXX" else int(full.group(1)),
                       int(full.group(2)), int(full.group(3)))
        except ValueError:
            return None
        if day > today():
            day = day - timedelta(days=7) if day - today() <= timedelta(days=7) else year_back(day)
        return day, day, formatted_date(day, include_year=True)
    week = re.fullmatch(r"(\d{4})-W(\d{2})(-WE)?", text)
    if week:
        monday = date.fromisocalendar(int(week.group(1)), int(week.group(2)), 1)
        if week.group(3):
            return monday + timedelta(days=5), monday + timedelta(days=6), "that weekend"
        return monday, monday + timedelta(days=6), f"the week of {formatted_date(monday)}"
    month = re.fullmatch(r"(\d{4}|XXXX)-(\d{2})", text)
    if month and 1 <= int(month.group(2)) <= 12:
        first = date(today().year if month.group(1) == "XXXX" else int(month.group(1)), int(month.group(2)), 1)
        if first > today():
            first = year_back(first)
        return first, last_of_month(first), first.strftime("%B %Y")
    if re.fullmatch(r"\d{4}", text):
        return date(int(text), 1, 1), date(int(text), 12, 31), text
    return None


# ------------------------------------------------------------------ time windows
MONTHS = {name: n for n, names in enumerate([
    "january jan", "february feb", "march mar", "april apr", "may", "june jun", "july jul",
    "august aug", "september sep sept", "october oct", "november nov", "december dec"], 1)
    for name in names.split()}
MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "twenty four": 24, "forty eight": 48,
                "few": 3, "couple of": 2}
NUMBER = r"\d+|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True))
UNIT_SECONDS = {"minute": 60, "min": 60, "hour": 3600, "hr": 3600, "day": 86400, "week": 604800}
UNIT = "|".join(UNIT_SECONDS)
RECENT_RES = [re.compile(rf"\b(?:last|past)\s+({NUMBER})\s+({UNIT})s?\b"),     # the last 24 hours
              re.compile(rf"\b({NUMBER})\s+({UNIT})s?\s+ago\b"),                # taken 24 hours ago
              re.compile(r"\b(?:last|past)\s+()(minute|hour|day)\b")]            # the past hour (a week stays a calendar week)
DAY_MONTH_RE = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({MONTH})\b(?:,?\s+(\d{{4}}))?")
MONTH_DAY_RE = re.compile(rf"\b({MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?")
NUMERIC_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?\b")   # 31/10, Australian order


def window(start, end, label, recent=False):
    """A time window: UTC ISO bounds [start, end), a label for the reply, and whether it is a
    span up to now ("in the last 24 hours") rather than calendar days ("from 30 Oct 2026")."""
    return {"start": start, "end": end, "label": label, "recent": recent}


def days_window(first, last, label=None):
    if label is None:
        label = (formatted_date(first, include_year=True) if first == last else
                 f"{formatted_date(first)} to {formatted_date(last, include_year=True)}")
    return window(*day_range(first, last), label)


def calendar_day(day_text, month_text, year_text):
    """A day the user named; without a year, the most recent one (never in the future)."""
    try:
        if year_text:
            year = int(year_text) + (2000 if len(year_text) == 2 else 0)
            return date(year, int(month_text), int(day_text))
        day = date(today().year, int(month_text), int(day_text))
    except ValueError:
        return None
    return year_back(day) if day > today() else day


def named_days(text):
    """Every single day the user named: today, yesterday and dates such as "29th October"."""
    days = []
    if re.search(r"\bday before yesterday\b", text):
        days.append(today() - timedelta(days=2))
        text = text.replace("day before yesterday", " ")
    if re.search(r"\byesterday\b", text):
        days.append(today() - timedelta(days=1))
    if re.search(r"\btoday\b", text):
        days.append(today())
    for match in DAY_MONTH_RE.finditer(text):
        days.append(calendar_day(match.group(1), MONTHS[match.group(2)], match.group(3)))
    for match in MONTH_DAY_RE.finditer(text):
        days.append(calendar_day(match.group(2), MONTHS[match.group(1)], match.group(3)))
    for match in NUMERIC_DATE_RE.finditer(text):
        days.append(calendar_day(match.group(1), match.group(2), match.group(3)))
    return [d for d in days if d]


def transcript_window(transcript):
    """The time window in what the user typed, and the numbers that belonged to it (so a
    "24" in "24 hours ago" is not also taken as a count), or (None, set())."""
    text = " ".join(str(transcript or "").lower().replace(",", " ").split())
    for pattern in RECENT_RES:
        match = pattern.search(text)
        if match:
            n = int(match.group(1)) if match.group(1).isdigit() else NUMBER_WORDS.get(match.group(1), 1)
            unit = "hour" if match.group(2) == "hr" else "minute" if match.group(2) == "min" else match.group(2)
            now = datetime.now(local_zone())
            label = f"the last {n} {unit}s" if n != 1 else f"the last {unit}"
            return window(iso(now - timedelta(seconds=n * UNIT_SECONDS[unit])), iso(now + timedelta(seconds=1)),
                          label, recent=True), {n}
    first_of_month = today().replace(day=1)
    monday = today() - timedelta(days=today().weekday())
    periods = {
        "this week": (monday, today(), "this week"),
        "last week": (monday - timedelta(days=7), monday - timedelta(days=1), None),
        "this month": (first_of_month, today(), "this month"),
        "last month": ((first_of_month - timedelta(days=1)).replace(day=1), first_of_month - timedelta(days=1), None),
        "this year": (today().replace(month=1, day=1), today(), "this year"),
    }
    for phrase, (first, last, label) in periods.items():
        if re.search(rf"\b{phrase}\b", text):
            return days_window(first, last, label), set()
    days = named_days(text)
    if days:
        numbers = {int(n) for n in re.findall(r"\d+", " ".join(
            m.group(0) for r in (DAY_MONTH_RE, MONTH_DAY_RE, NUMERIC_DATE_RE) for m in r.finditer(text)))}
        return days_window(min(days), max(days)), numbers
    return None, set()


def time_window(slots, transcript):
    """(window or None, numbers used by the time, date text Lex gave that could not be read)."""
    found, numbers = transcript_window(transcript)
    if found:
        return found, numbers, None
    date_text = slot_value(slots, "date")
    days = date_window(date_text)
    if days:
        return days_window(*days), numbers, None
    return None, numbers, date_text


def when_phrase(found, unread, default=""):
    if found:
        return f" {'in' if found['recent'] else 'from'} {found['label']}"
    return " (I did not understand the date, so I searched all dates)" if unread else default


# ------------------------------------------------------------------ replies
def listing(intro, lines, total):
    """Intro plus numbered lines, cut to fit one Lex message."""
    text = intro
    for n, line in enumerate(lines, 1):
        candidate = f"{text}\n{n}. {line}"
        if len(candidate) > MAX_MESSAGE - 60:
            return f"{text}\n...and {total - n + 1} more (open them in the results panel)."
        text = candidate
    if total > len(lines):
        text += f"\n...and {total - len(lines)} more (open them in the results panel)."
    return text


def file_line(item):
    tags = ", ".join(f"{n} {name}" for name, n in sorted((item.get("tags") or {}).items()))
    return f"{item.get('fileType', 'file')} ({tags or 'no species tagged'}) {item.get('fileUrl')}"


def find_sightings(slots, viewer_sub=None, transcript=""):
    species = normalise_tag(slot_value(slots, "species") or "")
    if not species:
        return "Which animal are you looking for? For example fox, feral pig, cane toad, cat, dog or rabbit.", []
    found, time_numbers, unread = time_window(slots, transcript)
    count = slot_value(slots, "count")
    minimum = int(float(count)) if count and re.fullmatch(r"\d+(\.0+)?", count) and 1 <= float(count) <= 9999 else 1
    if minimum in time_numbers and not re.search(rf"\b(?:at least|over|more than)\s+{minimum}\b", str(transcript)):
        minimum = 1       # Lex took the 24 of "24 hours ago" (or the 29 of "29th October") as a count
    items = sightings({species: minimum}, found and found["start"], found and found["end"], viewer_sub=viewer_sub)

    what = f"at least {minimum} {PLURALS.get(species, species)}" if minimum > 1 else PLURALS.get(species, species)
    # Without a date the reply says so, so a date Lex did not pick up is not mistaken for a filter.
    when = when_phrase(found, unread, default=" across all dates")
    results = [{"sha256": i["sha256"]} for i in items[:MAX_RESULTS]]
    if not items:
        return f"I found no photos or videos of {what}{when}.", results
    noun = "file" if len(items) == 1 else "files"
    return listing(f"I found {len(items)} {noun} with {what}{when}:", [file_line(i) for i in items[:MAX_RESULTS]],
                   len(items)), results


def find_uploads(slots, viewer_sub=None, transcript=""):
    """Everything the viewer may see that was uploaded in a time window, whatever the species."""
    found, _, unread = time_window(slots, transcript)
    if not found:
        now = datetime.now(local_zone())
        found = window(iso(now - timedelta(days=UPLOAD_DAYS)), iso(now + timedelta(seconds=1)),
                       f"the last {UPLOAD_DAYS} days", recent=True)
    items = uploads_between(found["start"], found["end"], viewer_sub=viewer_sub)
    when = (" (I did not understand the date, so I looked at the last 7 days)" if unread else "") + \
        f" {'in' if found['recent'] else 'from'} {found['label']}"
    results = [{"sha256": i["sha256"]} for i in items[:MAX_RESULTS]]
    if not items:
        return f"Nothing was uploaded{when}.", results
    noun = "file was" if len(items) == 1 else "files were"
    return listing(f"{len(items)} {noun} uploaded{when}:", [file_line(i) for i in items[:MAX_RESULTS]],
                   len(items)), results


def find_lost_pet(slots):
    species = slot_value(slots, "petSpecies")
    colour, breed = slot_value(slots, "colour"), slot_value(slots, "breed")
    if not (species or colour or breed):
        return ('Tell me about your pet, e.g. "help me find a lost ginger cat" or "I lost my black labrador". '
                "You can also search with a photo in the app."), []
    matches = find_lost_pets(species=species, colour=colour, breed=breed, days=LOST_PET_DAYS)
    described = " ".join(w for w in (colour, breed, species or ("" if breed else "pet")) if w)
    results = [{"sha256": item["sha256"], "score": score} for item, _, score in matches[:MAX_RESULTS]]
    if not matches:
        return (f"I found no public sightings of a {described} in the last {LOST_PET_DAYS} days. "
                "I can e-mail you when new cat or dog sightings arrive: subscribe in the app."), results
    lines = []
    for item, pet, score in matches[:MAX_RESULTS]:
        when = formatted_date(datetime.fromisoformat(item["createdAt"]).astimezone(local_zone()))
        looks = " ".join(w for w in (pet.get("colour"), pet.get("breed") or pet.get("species")) if w)
        lines.append(f"{looks}, seen {when}, match {round(score * 100)}% {item.get('fileUrl')}")
    noun = "sighting" if len(matches) == 1 else "sightings"
    return listing(f"I found {len(matches)} recent public {noun} that could be your {described}:", lines,
                   len(matches)), results


# ------------------------------------------------------------------ handler
def close(event, text, results):
    state = event["sessionState"]
    intent = state["intent"]
    attributes = dict(state.get("sessionAttributes") or {})
    attributes.update(results=json.dumps(results), resultsIntent=intent["name"])
    return {
        "sessionState": {
            "dialogAction": {"type": "Close"},
            "intent": {"name": intent["name"], "slots": intent.get("slots"), "state": "Fulfilled"},
            "sessionAttributes": attributes,
        },
        "messages": [{"contentType": "PlainText", "content": text}],
    }


def handler(event, context):
    intent = event["sessionState"]["intent"]
    slots, transcript = intent.get("slots") or {}, event.get("inputTranscript") or ""
    # Lex sessionId is set to the Cognito sub by POST /chat. Never expose
    # private sightings to another session in the bot's free-text answer.
    viewer = event.get("sessionId")
    if intent["name"] == "FindSightings":
        text, results = find_sightings(slots, viewer_sub=viewer, transcript=transcript)
    elif intent["name"] == "FindUploads":
        text, results = find_uploads(slots, viewer_sub=viewer, transcript=transcript)
    elif intent["name"] == "FindLostPet":
        text, results = find_lost_pet(slots)
    else:
        text, results = HELP, []
    return close(event, text, results)
