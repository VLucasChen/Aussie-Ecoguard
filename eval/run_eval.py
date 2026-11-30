"""Run the detector's own pipeline on the evaluation photos, with and without the CLIP second opinion.

    MODEL_DIR=<SpeciesNet folder> CLIP_DIR=<CLIP folder> python eval/run_eval.py

It imports services/gcp/detector/model.py, so it measures exactly the code the service runs: SpeciesNet
(MegaDetector, classifier, Australian geofence) with the label map, and the same configuration. Two variants
are scored on the same SpeciesNet output:

  speciesnet  the label map only, no second opinion
  full        the label map and the CLIP second opinion (what the service returns)

Predictions are written to eval/results/predictions.json; score them with eval/score.py.
"""
import copy
import csv
import json
import pathlib
import sys
import time

from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "services" / "gcp" / "detector"))
import model  # noqa: E402
from clip_check import score as clip_score  # noqa: E402

BATCH = 8
RESULTS = HERE / "results"


def tags_of(animals):
    counts = {}
    for animal in animals:
        counts[animal["species"]] = counts.get(animal["species"], 0) + 1
    return counts


def main():
    config = model.load_config()
    plain = copy.deepcopy(config)
    plain["secondOpinion"] = {}                       # no second opinion: the label map only
    rows = list(csv.DictReader((HERE / "manifest.csv").open()))
    speciesnet = model.get_model()
    RESULTS.mkdir(exist_ok=True)
    out, started = [], time.monotonic()
    for start in range(0, len(rows), BATCH):
        batch = rows[start:start + BATCH]
        paths = [HERE / "images" / f"{r['photo_id']}.jpg" for r in batch]
        raw = speciesnet.predict(filepaths=[str(p) for p in paths], country=config.get("country", "AUS"),
                                 run_mode="single_thread", progress_bars=False)
        by_path = {p["filepath"]: p for p in raw["predictions"]}
        for row, path in zip(batch, paths, strict=True):
            prediction = by_path.get(str(path), {})
            record = {"photo_id": row["photo_id"], "expected": row["expected"], "taxon": row["taxon"],
                      "failed": bool(prediction.get("failures"))}
            if not record["failed"]:
                with Image.open(path) as image:
                    rgb = image.convert("RGB")
                    for name, cfg in (("speciesnet", plain), ("full", config)):
                        animals = model.second_opinion(model.parse_prediction(prediction, cfg), rgb, cfg, clip_score)
                        record[name] = {"tags": tags_of(animals),
                                        "animals": [{k: a[k] for k in ("species", "score", "source") if k in a}
                                                    for a in animals]}
            out.append(record)
        done = len(out)
        print(f"{done}/{len(rows)} photos, {(time.monotonic() - started) / done:.1f} s per photo", flush=True)
        (RESULTS / "predictions.json").write_text(json.dumps(out, indent=1))
    print("model version:", prediction.get("model_version"))


if __name__ == "__main__":
    main()
