"""Detector post-processing, using real SpeciesNet output saved from a local run."""
import json
import os
import sys
from pathlib import Path

import pytest
from gcp_helpers import ROOT
from PIL import Image

sys.path.insert(0, str(ROOT / "services" / "gcp" / "detector"))
import model  # noqa: E402

PREDICTIONS = json.loads((ROOT / "tests" / "gcp" / "fixtures" / "speciesnet_predictions.json").read_text())
CONFIG = model.load_config()
IMAGE = Image.new("RGB", (640, 480))


def clip_says(label, probability=0.95):
    calls = []

    def scorer(crop, prompts):
        calls.append(crop.size)
        rest = (1 - probability) / (len(prompts) - 1)
        return {name: (probability if name == label else rest) for name in prompts}

    scorer.calls = calls
    return scorer


def run(name, scorer):
    animals = model.parse_prediction(PREDICTIONS[name], CONFIG)
    return model.summarise(model.second_opinion(animals, IMAGE, CONFIG, scorer), "4.0.3a")


def test_trusted_species_skip_clip_and_map_to_project_tags():
    scorer = clip_says("cane toad")
    result = run("fox/00.jpg", scorer)
    assert result["tags"] == {"fox": 1}
    assert result["animals"][0]["label"] == "red fox" and result["animals"][0]["source"] == "speciesnet"
    assert scorer.calls == []                      # SpeciesNet was trusted, CLIP never ran


def test_counts_every_box_of_a_species():
    assert run("feral_pig/04.jpg", clip_says("other"))["tags"]["feral pig"] == 5


@pytest.mark.parametrize("name, speciesnet_label", [("cane_toad/01.jpg", "animal"),
                                                   ("cane_toad/04.jpg", "yellow-spotted monitor")])
def test_clip_recovers_cane_toads_speciesnet_missed(name, speciesnet_label):
    result = run(name, clip_says("cane toad"))
    assert result["tags"] == {"cane toad": 1}
    [animal] = result["animals"]
    assert animal["source"] == "clip" and animal["speciesnetLabel"] == speciesnet_label


def test_unsure_clip_keeps_the_speciesnet_answer():
    result = run("cane_toad/04.jpg", clip_says("cane toad", probability=0.4))
    assert result["tags"] == {"yellow-spotted monitor": 1}


def test_clip_cannot_turn_a_box_into_a_label_it_is_not_allowed_to_accept():
    # "frog" is not acceptable, and "animal" is only a group, so the box is not a tag at all.
    assert run("cane_toad/01.jpg", clip_says("frog"))["tags"] == {}


def box(label, taxon, score=0.7):
    return {"label": "animal", "conf": 0.9, "bbox": [0.1, 0.1, 0.5, 0.5],
            "processed_classification": {"class": f"00000000-0000-0000-0000-000000000000;{taxon};{label}", "score": score}}


DOG = "mammalia;carnivora;canidae;canis;familiaris"
CAT = "mammalia;carnivora;felidae;felis;catus"
CARNIVORE = "mammalia;carnivora;;;"


def tags_for(detections, scorer):
    animals = model.parse_prediction({"detections": detections}, CONFIG)
    return model.summarise(model.second_opinion(animals, IMAGE, CONFIG, scorer), "4.0.3a")["tags"]


def test_a_dog_speciesnet_called_a_cat_is_corrected_by_clip():
    # The failure seen on a real pet video: one dog, "domestic cat" in some frames.
    assert tags_for([box("domestic cat", CAT)], clip_says("dog")) == {"dog": 1}


def test_overturning_a_named_pet_needs_a_surer_clip_than_naming_a_group():
    # A real photo: a cat carrying a rabbit, SpeciesNet "domestic cat" 0.97, CLIP "dog" 0.67.
    assert tags_for([box("domestic cat", CAT, score=0.97)], clip_says("dog", probability=0.67)) == {"cat": 1}
    assert tags_for([box("carnivorous mammal", CARNIVORE)], clip_says("dog", probability=0.67)) == {"dog": 1}


def test_a_carnivore_group_becomes_the_pet_clip_is_sure_of():
    assert tags_for([box("carnivorous mammal", CARNIVORE)], clip_says("dog")) == {"dog": 1}
    assert tags_for([box("carnivorous mammal", CARNIVORE)], clip_says("fox")) == {"fox": 1}


def test_unsure_clip_keeps_speciesnets_pet_and_drops_a_bare_group():
    assert tags_for([box("domestic dog", DOG)], clip_says("cat", probability=0.5)) == {"dog": 1}
    assert tags_for([box("carnivorous mammal", CARNIVORE)], clip_says("dog", probability=0.5)) == {}


def test_clip_cannot_make_a_carnivore_group_into_a_non_carnivore():
    assert tags_for([box("carnivorous mammal", CARNIVORE)], clip_says("kangaroo")) == {}
    assert tags_for([box("carnivorous mammal", CARNIVORE)], clip_says("cane toad")) == {}


def test_a_trusted_fox_is_never_second_guessed():
    scorer = clip_says("dog")
    assert tags_for([box("red fox", "mammalia;carnivora;canidae;vulpes;vulpes")], scorer) == {"fox": 1}
    assert scorer.calls == []


def test_groups_are_not_tags_but_mapped_groups_and_species_are():
    detections = [box("animal", ";;;;"), box("mammal", "mammalia;;;;"),
                  box("rabbit and hare family", "mammalia;lagomorpha;leporidae;;"),     # in the label map
                  box("short-beaked echidna", "mammalia;monotremata;tachyglossidae;tachyglossus;aculeatus")]
    assert tags_for(detections, clip_says("other")) == {"rabbit": 1, "short-beaked echidna": 1}


def test_real_pig_photo_no_longer_tags_the_extra_boxes_as_animal():
    assert run("feral_pig/04.jpg", clip_says("other"))["tags"] == {"feral pig": 5}


@pytest.mark.parametrize("taxon, expected", [
    ("uuid;mammalia;carnivora;canidae;vulpes;vulpes;red fox", True),
    ("uuid;mammalia;carnivora;canidae;canis;lupus dingo;dingo", True),
    ("uuid;mammalia;carnivora;;;;carnivorous mammal", False),
    ("uuid;;;;;;animal", False),
    ("", False),
])
def test_is_species(taxon, expected):
    assert model.is_species(taxon) is expected


def test_boxes_nobody_can_name_are_dropped():
    prediction = {"detections": [
        {"label": "animal", "conf": 0.9, "bbox": [0, 0, 0.5, 0.5],
         "processed_classification": {"class": "f1856211-cfb7-4a5b-9158-c0f72fd09ee6;;;;;;blank", "score": 0.6}},
        {"label": "human", "conf": 0.9, "bbox": [0, 0, 0.5, 0.5]},
        {"label": "animal", "conf": 0.1, "bbox": [0, 0, 0.5, 0.5]},       # below the detection threshold
    ]}
    animals = model.parse_prediction(prediction, CONFIG)
    assert len(animals) == 1
    assert model.second_opinion(animals, IMAGE, CONFIG, clip_says("other")) == []


def test_crop_uses_relative_box():
    from clip_check import crop
    assert crop(IMAGE, [0.25, 0.5, 0.5, 0.25]).size == (320, 120)


def fake_describer(scores):
    calls = []

    def describer(crop, groups):
        calls.append(sorted(groups))
        return {group: scores[group] for group in groups}, "EMBEDDING"

    describer.calls = calls
    return describer


def test_pets_get_colour_breed_and_embedding():
    animals = [{"species": "cat", "bbox": [0, 0, 0.5, 0.5]}, {"species": "fox", "bbox": [0.5, 0.5, 0.5, 0.5]}]
    describer = fake_describer({"colour": {"ginger": 0.7, "tabby": 0.2, "black": 0.06, "white": 0.04},
                                "breed": {"domestic shorthair": 0.9, "siamese": 0.1}})
    cat, fox = model.describe_pets(animals, IMAGE, CONFIG, describer)
    assert cat["colour"] == "ginger" and cat["colours"] == {"ginger": 0.7, "tabby": 0.2, "black": 0.06}   # top 3
    assert cat["breed"] == "domestic shorthair" and cat["embedding"] == "EMBEDDING"
    assert "colour" not in fox and describer.calls == [["breed", "colour"]]   # only pets are described


def test_pet_prompts_come_from_configuration():
    seen = {}

    def describer(crop, groups):
        seen.update(groups)
        return {g: {next(iter(p)): 1.0} for g, p in groups.items()}, "E"

    model.describe_pets([{"species": "dog", "bbox": [0, 0, 1, 1]}], IMAGE, CONFIG, describer)
    assert seen["breed"]["kelpie"] == "a photo of a kelpie" and seen["colour"]["black"] == "a photo of a black dog"


def test_embedding_is_float16_base64():
    import base64
    import struct

    from clip_check import encode_embedding
    raw = base64.b64decode(encode_embedding([0.5, -0.25, 1.0]))
    assert struct.unpack("<3e", raw) == (0.5, -0.25, 1.0)


# ------------------------------------------------------------------ model files on the volume
DETECTOR_URL = "https://github.com/agentmorris/MegaDetector/releases/download/v5.0/md_v5a.0.1.pt"
SPECIESNET_WEIGHTS = "https___github.com_agentmorris_MegaDetector_releases_download_v5.0_md_v5a.0.1.pt"
SPECIESNET_FILES = ["always_crop.pt", "labels.txt", "taxonomy.txt", "geofence.json", SPECIESNET_WEIGHTS, "info.json"]
CLIP_FILES = ["config.json", "preprocessor_config.json", "vocab.json", "merges.txt", "pytorch_model.bin"]


@pytest.fixture
def volume(tmp_path, monkeypatch):
    """A model volume laid out the way upload_model.sh fills it."""
    speciesnet, clip = tmp_path / "speciesnet", tmp_path / "clip"
    speciesnet.mkdir(), clip.mkdir()
    for name in SPECIESNET_FILES:
        (speciesnet / name).write_text("x")
    (speciesnet / "info.json").write_text(json.dumps({
        "classifier": "always_crop.pt", "classifier_labels": "labels.txt", "taxonomy": "taxonomy.txt",
        "geofence": "geofence.json", "detector": DETECTOR_URL}))
    for name in CLIP_FILES:
        (clip / name).write_text("x")
    monkeypatch.setenv("MODEL_DIR", str(speciesnet))
    monkeypatch.setenv("CLIP_DIR", str(clip))
    return speciesnet, clip


def test_a_complete_volume_has_nothing_missing(volume):
    assert model.missing_model_files() == []


def test_megadetector_weights_must_carry_the_name_speciesnet_looks_for(volume):
    speciesnet, _ = volume
    (speciesnet / SPECIESNET_WEIGHTS).rename(speciesnet / "md_v5a.0.1.pt")      # what the old upload script stored
    assert model.missing_model_files() == [f"{speciesnet}/{SPECIESNET_WEIGHTS}"]


def test_speciesnet_really_derives_the_same_weights_name(volume):
    # The rule in missing_model_files() is a copy of speciesnet.utils.ModelInfo._url_to_filename.
    speciesnet = pytest.importorskip("speciesnet.utils")
    assert speciesnet.ModelInfo._url_to_filename(None, DETECTOR_URL) == SPECIESNET_WEIGHTS


@pytest.mark.parametrize("name", CLIP_FILES)
def test_every_clip_file_is_needed(volume, name):
    _, clip = volume
    (clip / name).unlink()
    assert len(model.missing_model_files()) == 1 and name.split(".")[0] in model.missing_model_files()[0]


def test_clip_weights_may_be_safetensors(volume):
    _, clip = volume
    (clip / "pytorch_model.bin").rename(clip / "model.safetensors")
    assert model.missing_model_files() == []


def test_unset_or_empty_folders_are_reported(volume, monkeypatch, tmp_path):
    monkeypatch.setenv("MODEL_DIR", str(tmp_path / "nothing"))
    assert model.missing_model_files() == [f"{tmp_path}/nothing/info.json"]
    monkeypatch.delenv("CLIP_DIR")
    assert "must both be set" in model.missing_model_files()[0]


# ------------------------------------------------------------------ warm-up at container start
def test_warm_up_loads_from_a_local_copy_and_then_deletes_it(volume, monkeypatch, tmp_path):
    import clip_check
    seen = {}

    def load_speciesnet(path):
        seen["speciesnet"] = (path, sorted(p.name for p in Path(path).iterdir()))

    def load_clip(path):
        seen["clip"] = (path, sorted(p.name for p in Path(path).iterdir()))

    monkeypatch.setattr(model, "get_model", load_speciesnet)
    monkeypatch.setattr(clip_check, "get_clip", load_clip)
    stage = tmp_path / "stage"
    stage.mkdir()
    timings = model.warm_up(stage_root=stage)

    speciesnet, clip = volume
    assert seen["speciesnet"][0].startswith(str(stage)) and seen["clip"][0].startswith(str(stage))  # not the mount
    assert seen["speciesnet"][1] == sorted(SPECIESNET_FILES) and seen["clip"][1] == sorted(CLIP_FILES)
    assert list(stage.iterdir()) == []                     # the copy is gone once the models are loaded
    assert set(timings) == {"copySeconds", "loadSeconds"}


def test_warm_up_can_read_the_mount_directly(volume, monkeypatch):
    import clip_check
    paths = []
    monkeypatch.setenv("STAGE_MODELS", "false")
    monkeypatch.setattr(model, "get_model", paths.append)
    monkeypatch.setattr(clip_check, "get_clip", paths.append)
    assert set(model.warm_up()) == {"loadSeconds"}
    assert paths == [os.environ["MODEL_DIR"], os.environ["CLIP_DIR"]]


def test_a_failed_load_still_removes_the_copy(volume, monkeypatch, tmp_path):
    def broken(path):
        raise RuntimeError("bad weights")

    monkeypatch.setattr(model, "get_model", broken)
    stage = tmp_path / "stage"
    stage.mkdir()
    with pytest.raises(RuntimeError):
        model.warm_up(stage_root=stage)
    assert list(stage.iterdir()) == []
