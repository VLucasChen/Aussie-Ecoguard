"""Build the data for the web UI's demo mode from real detector output.

Runs the detector's own pipeline (SpeciesNet + CLIP, services/gcp/detector) on a few of the evaluation photos and
writes web/public/demo/: the photos (as served by iNaturalist, at most 500 px), 256 px thumbnails made the way the
thumbnail function makes them, and fixtures.json with each photo's SHA-256, tags and, for cats and dogs, the colour,
breed and CLIP embedding the lost-pet search compares. Run after eval/fetch_dataset.py:

    MODEL_DIR=<SpeciesNet> CLIP_DIR=<CLIP> python web/scripts/build-demo-data.py
"""
import csv
import hashlib
import json
import pathlib
import shutil
import sys

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "gcp" / "detector"))
import model  # noqa: E402

OUT = ROOT / "web" / "public" / "demo"
IMAGES = ROOT / "eval" / "images"
# Sightings already "in the system" (hours ago they were uploaded), and sample photos visitors can upload or query with.
STORE = {
    "fox": ["326263979", "603545767", "459618602", "504508132"], "feral pig": ["244568444", "727639918", "243146041"],
    "cane toad": ["170855798", "605493562", "245649201"], "rabbit": ["223884788", "762660832", "227760554"],
    "cat": ["152150592", "351640611", "650637573", "173959492", "647717042"],
    "dog": ["52746014", "4565267", "310086", "24395174", "336304984"],
    "native": ["262735841", "586427647", "14939394", "594056522"],
}
SAMPLES = {"fox": "264025835", "cane toad": "633434421", "cat": "577621444", "dog": "285825366", "rabbit": "305725263"}
ANIMAL_FIELDS = ("species", "score", "bbox", "colour", "colours", "breed", "breeds", "embedding")


def thumbnail(src, dst):
    image = Image.open(src).convert("RGB")
    scale = min(256 / image.width, 256 / image.height, 1.0)
    image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.LANCZOS).save(dst, quality=75)


def main():
    manifest = {r["photo_id"]: r for r in csv.DictReader((ROOT / "eval" / "manifest.csv").open())}
    for sub in ("photos", "thumbs"):
        (OUT / sub).mkdir(parents=True, exist_ok=True)
    ids = [i for group in STORE.values() for i in group] + list(SAMPLES.values())
    paths = [IMAGES / f"{i}.jpg" for i in ids]
    results = dict(zip(ids, model.detect(paths, model.load_config()), strict=True))
    entries = []
    for n, photo_id in enumerate(ids):
        src = IMAGES / f"{photo_id}.jpg"
        shutil.copyfile(src, OUT / "photos" / f"{photo_id}.jpg")
        thumbnail(src, OUT / "thumbs" / f"{photo_id}.jpg")
        result, row = results[photo_id], manifest[photo_id]
        entries.append({
            "id": photo_id, "sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
            "sample": photo_id in SAMPLES.values(), "hoursAgo": 3 + 9 * n,
            "tags": result.get("tags", {}),
            "animals": [{k: a[k] for k in ANIMAL_FIELDS if a.get(k) is not None} for a in result.get("animals", [])],
            "credit": {"source": row["source"], "licence": row["licence"], "attribution": row["attribution"],
                       "taxon": row["taxon"]},
        })
        print(photo_id, result.get("tags"))
    (OUT / "fixtures.json").write_text(json.dumps({"model": "SpeciesNet 4.0.3a + CLIP ViT-B/32", "photos": entries}))


if __name__ == "__main__":
    main()
