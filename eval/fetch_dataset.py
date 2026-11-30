"""Build the evaluation set: openly licensed iNaturalist photos taken in Australia.

Writes manifest.csv (one row per photo: expected tag, source, licence, attribution) and downloads the
photos into eval/images/ (not committed). Re-running with the same manifest downloads the same photos.

    python eval/fetch_dataset.py               # build manifest.csv if missing, then download
    python eval/fetch_dataset.py --rebuild     # query iNaturalist again for a new manifest

The photos are ordinary photos taken by people, like the uploads the system receives, not camera-trap frames.
"""
import argparse
import csv
import json
import pathlib
import time
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.csv"
IMAGES = HERE / "images"
API = "https://api.inaturalist.org/v1/observations"
AUSTRALIA = 6744                     # iNaturalist place id
LICENCES = "cc-by,cc-by-sa,cc0"
USER_AGENT = "aussie-ecoguard-eval/1.0"

# Expected tag -> iNaturalist taxon. Targets are what the system tags; natives are negatives (no target tag expected).
TARGETS = {"fox": "Vulpes vulpes", "feral pig": "Sus scrofa", "cane toad": "Rhinella marina",
           "rabbit": "Oryctolagus cuniculus", "cat": "Felis catus", "dog": "Canis familiaris"}
NATIVES = ["Macropus giganteus", "Trichosurus vulpecula", "Vombatus ursinus", "Tachyglossus aculeatus",
           "Dromaius novaehollandiae", "Phascolarctos cinereus", "Litoria caerulea", "Varanus varius"]
PER_TARGET, PER_NATIVE = 25, 10
FIELDS = ["expected", "taxon", "observation_id", "photo_id", "photo_url", "licence", "attribution", "source"]


def query(taxon, count):
    # Pets are usually "casual" observations (not wild), so the research-grade filter applies to wild animals only.
    params = {"taxon_name": taxon, "place_id": AUSTRALIA, "photo_license": LICENCES, "per_page": min(count * 2, 200),
              "order_by": "votes", "photos": "true"}
    if taxon not in ("Felis catus", "Canis familiaris"):
        params["quality_grade"] = "research"
    request = urllib.request.Request(f"{API}?{urllib.parse.urlencode(params)}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        results = json.load(response)["results"]
    rows = []
    for observation in results:
        photo = observation["photos"][0]
        if photo.get("license_code") not in LICENCES.split(","):
            continue
        rows.append({"taxon": taxon, "observation_id": observation["id"], "photo_id": photo["id"],
                     "photo_url": photo["url"].replace("/square.", "/medium."), "licence": photo["license_code"],
                     "attribution": photo.get("attribution", ""),
                     "source": f"https://www.inaturalist.org/observations/{observation['id']}"})
        if len(rows) == count:
            break
    time.sleep(1.1)                      # iNaturalist asks for at most about one request per second
    return rows


def build_manifest():
    rows = []
    for tag, taxon in TARGETS.items():
        rows += [{"expected": tag, **r} for r in query(taxon, PER_TARGET)]
    for taxon in NATIVES:
        rows += [{"expected": "", **r} for r in query(taxon, PER_NATIVE)]
    with MANIFEST.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return rows


def read_manifest():
    with MANIFEST.open(newline="") as f:
        return list(csv.DictReader(f))


def download(rows):
    IMAGES.mkdir(exist_ok=True)
    for row in rows:
        path = IMAGES / f"{row['photo_id']}.jpg"
        if path.exists():
            continue
        request = urllib.request.Request(row["photo_url"], headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=60) as response:
            path.write_bytes(response.read())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rebuild", action="store_true", help="query iNaturalist for a new manifest")
    args = parser.parse_args()
    rows = build_manifest() if args.rebuild or not MANIFEST.exists() else read_manifest()
    download(rows)
    print(f"{len(rows)} photos in {MANIFEST.name}, images in {IMAGES}")
