"""Species detection: MegaDetector boxes -> SpeciesNet species (geofenced) -> CLIP second opinion.

MegaDetector, an entry model allowed by the spec, finds animals; the SpeciesNet classifier
names each box, and its ensemble applies the Australian geofence and rolls uncertain
answers up the taxonomy. Boxes SpeciesNet does not place in a trusted target species get a
zero-shot CLIP second opinion, which recovers cane toads; cats and dogs are then described
(colour, breed, embedding) for the lost-pet search. Models and thresholds come from
configuration (MODEL_DIR, CLIP_DIR, model_config.json), never from code, so a new model
version is a configuration change.
"""
import json
import os
import threading
from collections import Counter
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).with_name("model_config.json")
NO_ANIMAL = {"blank", "no cv result", "human", "vehicle", ""}

_lock = threading.Lock()
_predict_lock = threading.Lock()   # one inference at a time per container
_model = None


def load_config(path=None):
    with open(path or os.environ.get("MODEL_CONFIG", DEFAULT_CONFIG)) as f:
        return json.load(f)


def get_model(model_dir=None):
    """Load SpeciesNet once per container."""
    global _model
    with _lock:
        if _model is None:
            from speciesnet import SpeciesNet   # heavy import, kept out of tests
            _model = SpeciesNet(model_dir or os.environ["MODEL_DIR"])
    return _model


def warm_up(stage_root=None):
    """Load every model before the instance takes requests (called once per container at start).

    Reading the weights straight from the Cloud Storage mount took about 7 minutes: loading does
    many small reads, each a round trip to Cloud Storage. So the folders are first copied in one
    sequential pass to local disk (in memory on Cloud Run, about 1.1 GB), loaded from there in
    about half a minute, and the copy is deleted: nothing is read from the files after loading.
    Set STAGE_MODELS=false to load from the mount directly. Returns the seconds each step took.
    """
    import shutil
    import time
    import clip_check
    timings, start = {}, time.monotonic()
    model_dir, clip_dir = os.environ["MODEL_DIR"], os.environ["CLIP_DIR"]
    staged = None
    if os.environ.get("STAGE_MODELS", "true").lower() == "true":
        import tempfile
        staged = Path(tempfile.mkdtemp(prefix="models-", dir=stage_root))
        model_dir = shutil.copytree(model_dir, staged / "speciesnet")
        clip_dir = shutil.copytree(clip_dir, staged / "clip")
        timings["copySeconds"] = round(time.monotonic() - start, 1)
    try:
        loaded = time.monotonic()
        get_model(str(model_dir))
        clip_check.get_clip(str(clip_dir))
        timings["loadSeconds"] = round(time.monotonic() - loaded, 1)
    finally:
        if staged is not None:
            shutil.rmtree(staged, ignore_errors=True)
    return timings


def missing_model_files():
    """Model files the detector needs but cannot find, so a half-filled model volume shows up in
    /health instead of at the first image. Nothing is loaded, only looked for."""
    model_dir, clip_dir = os.environ.get("MODEL_DIR"), os.environ.get("CLIP_DIR")
    if not model_dir or not clip_dir:
        return ["MODEL_DIR and CLIP_DIR must both be set"]
    missing = []
    try:
        info = json.loads((Path(model_dir) / "info.json").read_text())
        needed = [info[k] for k in ("classifier", "classifier_labels", "taxonomy", "geofence")]
        detector = info["detector"]
        if detector.startswith(("http://", "https://")):
            # SpeciesNet looks for the weights under the URL as a file name and, if they are not
            # there, downloads them into the model folder, which is read-only on Cloud Run.
            detector = detector.split("?")[0].replace(":", "_").replace("/", "_")
        needed += [detector, "info.json"]
    except (OSError, ValueError, KeyError):
        return [f"{model_dir}/info.json"]
    missing += [f"{model_dir}/{name}" for name in needed if not (Path(model_dir) / name).is_file()]
    clip = Path(clip_dir)
    missing += [f"{clip_dir}/{name}" for name in ("config.json", "preprocessor_config.json", "vocab.json", "merges.txt")
                if not (clip / name).is_file()]
    if not any((clip / name).is_file() for name in ("model.safetensors", "pytorch_model.bin")):
        missing.append(f"{clip_dir}/model.safetensors or pytorch_model.bin")
    return missing


def common_name(taxon):
    """"<uuid>;mammalia;...;vulpes;vulpes;red fox" -> "red fox"."""
    return str(taxon or "").split(";")[-1].strip().lower()


def is_species(taxon):
    """True for a species ("...;vulpes;vulpes;red fox"), False for a broader group the ensemble
    rolled up to when unsure ("mammalia;carnivora;;;;carnivorous mammal", ";;;;;animal")."""
    fields = str(taxon or "").split(";")
    return len(fields) >= 7 and bool(fields[5].strip())


def parse_prediction(prediction, config):
    """Animals in one SpeciesNet prediction, with project tags (label map applied)."""
    label_map = config.get("labelMap", {})
    threshold = float(config.get("detectionThreshold", 0.2))
    animals = []
    for detection in prediction.get("detections", []):
        if detection.get("label") != "animal" or detection.get("conf", 0) < threshold:
            continue
        processed = detection.get("processed_classification") or {}
        name = common_name(processed.get("class"))
        animals.append({
            "species": "" if name in NO_ANIMAL else label_map.get(name, name),
            # A broad group ("carnivorous mammal") is not a tag unless the label map names it.
            "group": not is_species(processed.get("class")) and name not in label_map,
            "label": name,
            "score": round(float(processed.get("score", 0)), 4),
            "detectionScore": round(float(detection["conf"]), 4),
            "bbox": detection.get("bbox"),   # [x, y, width, height], relative to the image
            "source": "speciesnet",
        })
    return animals


def second_opinion(animals, image, config, scorer):
    """Let CLIP re-check the boxes SpeciesNet is least reliable on, then keep species only.

    * A box outside the trusted species may become an "accept" species (cane toad).
    * A box whose SpeciesNet label is listed under "refine" may become only one of the species
      listed for it: SpeciesNet, trained on camera-trap images, mixes up pet cats and dogs in
      ordinary photos and video, or names only a group ("carnivorous mammal").
    CLIP's answer counts only if it is its top choice with at least minScore (overrideMinScore
    to overturn a cat or dog SpeciesNet named); otherwise SpeciesNet's answer stands. Boxes left with only a group name are dropped: a group is not a
    species to monitor or search for.
    """
    settings = config.get("secondOpinion") or {}
    trusted, accept = set(settings.get("trusted", [])), set(settings.get("accept", []))
    refine, prompts = settings.get("refine") or {}, settings.get("prompts")
    min_score = float(settings.get("minScore", 0.6))
    # Overturning a species SpeciesNet did name (cat -> dog) needs more certainty than naming a group.
    override_min_score = float(settings.get("overrideMinScore", 0.8))
    for animal in animals:
        if animal["label"] in refine:      # only the species that label can sensibly be
            allowed = set(refine[animal["label"]])
        else:
            allowed = accept if animal["species"] not in trusted else set()
        if not allowed or not prompts or animal.get("bbox") is None:
            continue
        from clip_check import crop
        scores = scorer(crop(image, animal["bbox"]), prompts)
        best = max(scores, key=scores.get)
        needed = override_min_score if animal["label"] in refine and not animal["group"] else min_score
        if best in allowed and scores[best] >= needed and best != animal["species"]:
            animal.update(species=best, score=round(scores[best], 4), source="clip", group=False,
                          speciesnetLabel=animal["label"], label=best)
    # Boxes nobody could name (SpeciesNet said "blank") and unresolved groups are dropped.
    return [{k: v for k, v in a.items() if k != "group"} for a in animals if a["species"] and not a.get("group")]


def describe_pets(animals, image, config, describer):
    """Add colour, breed (top choices with probabilities) and an embedding to every pet."""
    settings = config.get("pets") or {}
    top = int(settings.get("top", 3))
    for animal in animals:
        species = animal["species"]
        if species not in settings.get("species", []) or animal.get("bbox") is None:
            continue
        from clip_check import crop
        groups = {group: settings[f"{group}s"][species] for group in ("colour", "breed")}
        scores, embedding = describer(crop(image, animal["bbox"]), groups)
        for group, probabilities in scores.items():
            best = sorted(probabilities.items(), key=lambda kv: -kv[1])[:top]
            animal[group] = best[0][0]
            animal[f"{group}s"] = {label: round(p, 4) for label, p in best}
        animal["embedding"] = embedding
    return animals


def summarise(animals, model_version):
    return {"tags": dict(Counter(a["species"] for a in animals)), "animals": animals, "model": model_version}


def detect(paths, config, scorer=None, describer=None):
    """Run the models on local image files; returns one result per path, in order."""
    from PIL import Image
    if scorer is None:
        from clip_check import score as scorer
    if describer is None:
        from clip_check import describe as describer
    speciesnet = get_model()
    with _predict_lock:
        raw = speciesnet.predict(filepaths=[str(p) for p in paths], country=config.get("country", "AUS"),
                                 run_mode="single_thread", progress_bars=False)
        by_path = {p["filepath"]: p for p in raw["predictions"]}
        results = []
        for path in paths:
            prediction = by_path.get(str(path), {})
            if prediction.get("failures"):
                results.append({"tags": {}, "animals": [], "error": "The image could not be processed."})
                continue
            animals = parse_prediction(prediction, config)
            with Image.open(path) as image:
                rgb = image.convert("RGB")
                animals = describe_pets(second_opinion(animals, rgb, config, scorer), rgb, config, describer)
            results.append(summarise(animals, prediction.get("model_version")))
    return results
