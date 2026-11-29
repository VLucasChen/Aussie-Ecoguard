"""Searches shared by the query API and the chatbot: sightings by date, and lost pets.

Lost-pet search (spec 4.3) looks at recent public sightings only (GSI1, newest first) and
compares the pets the detector described there (colour, breed, CLIP embedding; see
services/gcp/detector) with either the owner's words or a photo of the missing pet.
"""
import base64
import os
import struct
from datetime import datetime, time, timedelta, timezone

from boto3.dynamodb.conditions import Attr, Key

from .files import can_view_file, files_with_tags, get_files, table

DEFAULT_DAYS = 30
MAX_DAYS = 365
MAX_CANDIDATES = 2000
MAX_MATCHES = 20
MIN_ATTRIBUTE = 0.1

# Words owners use -> the detector's labels (model_config.json "pets").
COLOUR_SYNONYMS = {
    "orange": "ginger", "red": "ginger", "gray": "grey", "gold": "golden", "yellow": "golden",
    "tortie": "tortoiseshell", "tuxedo": "black and white", "tricolour": "calico", "tri-colour": "calico",
}
BREED_SYNONYMS = {
    "lab": "labrador retriever", "labrador": "labrador retriever", "golden": "golden retriever",
    "husky": "siberian husky", "staffy": "staffordshire bull terrier", "staffie": "staffordshire bull terrier",
    "jack russell": "jack russell terrier", "cavalier": "cavalier king charles spaniel",
    "heeler": "australian cattle dog", "blue heeler": "australian cattle dog", "cattle dog": "australian cattle dog",
    "alsatian": "german shepherd", "sausage dog": "dachshund", "mixed": "mixed breed", "mutt": "mixed breed",
    "moggy": "domestic shorthair",
}


# ------------------------------------------------------------------ time
def local_zone():
    """The users' time zone for "yesterday" (Lex resolves relative dates in the same zone)."""
    name = os.environ.get("TIME_ZONE", "Australia/Melbourne")
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:   # noqa: BLE001 - no tz database: fall back to AEST
        return timezone(timedelta(hours=10))


def iso(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def day_range(first_day, last_day):
    """Local calendar days [first_day, last_day] -> (start, end) as UTC ISO strings."""
    zone = local_zone()
    start = datetime.combine(first_day, time.min, zone)
    end = datetime.combine(last_day + timedelta(days=1), time.min, zone)
    return iso(start), iso(end)


def sightings(tag_counts, start=None, end=None, viewer_sub=None):
    """Visible ready files matching tags in [start, end), newest first."""
    items = get_files(files_with_tags(tag_counts))
    items = [i for i in items if can_view_file(i, viewer_sub)
             and (start is None or i.get("createdAt", "") >= start)
             and (end is None or i.get("createdAt", "") < end)]
    return sorted(items, key=lambda i: i.get("createdAt", ""), reverse=True)


def recent_public_files(days, now=None):
    """Public, tagged files from the last `days` days (GSI1 is the recent-files index)."""
    since = iso((now or datetime.now(timezone.utc)) - timedelta(days=days))
    items, kwargs = [], {
        "IndexName": "GSI1",
        "KeyConditionExpression": Key("GSI1PK").eq("FILE") & Key("GSI1SK").gte(since),
        "FilterExpression": Attr("visibility").eq("public"),
        "ScanIndexForward": False,
    }
    while len(items) < MAX_CANDIDATES:
        page = table().query(**kwargs)
        items.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return items[:MAX_CANDIDATES]


def uploads_between(start, end, viewer_sub=None):
    """Tagged files uploaded in [start, end) that the viewer may see, newest first (GSI1)."""
    items, kwargs = [], {
        "IndexName": "GSI1",
        "KeyConditionExpression": Key("GSI1PK").eq("FILE") & Key("GSI1SK").between(start, end),
        "ScanIndexForward": False,
    }
    while len(items) < MAX_CANDIDATES:
        page = table().query(**kwargs)
        items.extend(i for i in page["Items"] if i.get("GSI1SK", "") < end and can_view_file(i, viewer_sub))
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return items[:MAX_CANDIDATES]


# ------------------------------------------------------------------ lost pets
def wanted_words(text, synonyms):
    """The owner's words and what they usually mean: "red" -> ("red", "ginger")."""
    words = " ".join(str(text or "").lower().replace("-", " ").split())
    if not words:
        return ()
    return tuple(dict.fromkeys([words, synonyms.get(words, words)]))


def probabilities(value):
    return {k: float(v) for k, v in (value or {}).items()}


def attribute_score(wanted, choices, exact=False):
    """How strongly a pet's top choices support any of the owner's words; 0 if none does.

    Colours must match exactly ("white" is not "black and white"); a breed word may be part
    of the label ("shorthair" matches "domestic shorthair" and "british shorthair"). Choices
    the detector gave less than MIN_ATTRIBUTE are not evidence.
    """
    return max((p for label, p in probabilities(choices).items() for word in wanted
                if p >= MIN_ATTRIBUTE and (word == label if exact else word in label)), default=0.0)


def decode_embedding(text):
    raw = base64.b64decode(text)
    return struct.unpack(f"<{len(raw) // 2}e", raw)


def overlap(a, b):
    """Histogram intersection of two top-k probability maps (1.0 = same answer, equally sure)."""
    a, b = probabilities(a), probabilities(b)
    return sum(min(p, b[label]) for label, p in a.items() if label in b)


def image_score(query, pet):
    """Blend of CLIP embedding similarity, breed overlap and colour overlap, in [0, 1].

    Raw cosine similarity between any two dogs is already ~0.7, so it is rescaled from
    [0.6, 1.0] to [0, 1] before blending.
    """
    if not pet.get("embedding"):
        return 0.0
    cosine = sum(x * y for x, y in zip(decode_embedding(query["embedding"]), decode_embedding(pet["embedding"])))
    similarity = min(max((cosine - 0.6) / 0.4, 0.0), 1.0)
    return 0.5 * similarity + 0.25 * overlap(query.get("breeds"), pet.get("breeds")) \
        + 0.25 * overlap(query.get("colours"), pet.get("colours"))


def public_pet(pet):
    return {"species": pet.get("species"), "colour": pet.get("colour"), "breed": pet.get("breed"),
            "bbox": [float(v) for v in pet.get("bbox") or []]}


def find_lost_pets(species=None, colour=None, breed=None, query_pet=None, days=DEFAULT_DAYS, now=None):
    """Recent public sightings of pets like the one described, best match first.

    Describe the pet with words (species / colour / breed; every word given must match)
    or pass `query_pet`, the detector's description of the owner's photo. A photo returns every
    sighting of that species in the window, the most alike first (image_score): a weak match
    is ranked lower, not hidden, so the owner sees the whole range and decides.
    Returns [(file item, pet, score)].
    """
    colour = wanted_words(colour, COLOUR_SYNONYMS)
    breed = wanted_words(breed, BREED_SYNONYMS)
    if query_pet:
        species = query_pet.get("species") or species
    matches = []
    for item in recent_public_files(days, now):
        best = None
        for pet in item.get("animals") or []:
            if species and pet.get("species") != species:
                continue
            if query_pet:
                score = image_score(query_pet, pet)
            else:
                if "colours" not in pet and (colour or breed):
                    continue
                scores = [attribute_score(colour, pet.get("colours"), exact=True) if colour else None,
                          attribute_score(breed, pet.get("breeds")) if breed else None]
                scores = [s for s in scores if s is not None]
                if any(s == 0 for s in scores):
                    continue
                if not scores and not species and pet.get("species") not in ("cat", "dog"):
                    continue        # "any lost pet" means cats and dogs
                score = sum(scores) / len(scores) if scores else float(pet.get("score", 0))
            if best is None or score > best[1]:
                best = (pet, score)
        if best:
            matches.append((item, best[0], round(best[1], 4)))
    matches.sort(key=lambda m: (m[2], m[0].get("createdAt", "")), reverse=True)
    return matches[:MAX_MATCHES]
