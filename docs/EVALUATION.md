# Evaluation

How well does the detector name the animals in a photo, and does the CLIP second opinion earn its place? This is a
measurement of the pipeline the service runs, on photos it has not seen.

## Method

- **Data.** 420 photos from [iNaturalist](https://www.inaturalist.org), all taken in Australia and openly licensed (CC BY,
  CC BY-SA or CC0). Six target species with 50 photos each (fox, feral pig, cane toad, rabbit, domestic cat, domestic
  dog), plus 120 photos of native animals that must **not** get a target tag: kangaroo, possum, wombat, echidna, emu, koala,
  green tree frog and lace monitor, 15 each. Wild animals are research-grade observations (a community agreed on the
  species); cats and dogs are pets, so those are casual observations. The photo list, licences and credits are in
  [`eval/manifest.csv`](../eval/manifest.csv); the photos are downloaded, not stored here.
- **What is run.** [`eval/run_eval.py`](../eval/run_eval.py) imports the detector's own code
  (`services/gcp/detector/model.py` and its `model_config.json`) and runs SpeciesNet 4.0.3a, which includes MegaDetector
  and the Australian geofence, once per photo. It then scores two variants on that same output: the label map alone
  (**SpeciesNet alone**) and the label map plus the CLIP second opinion (**SpeciesNet + CLIP**, what the service returns).
- **Scoring.** A photo is correct for a species if that species is among the tags returned. A photo of a native animal
  is wrong if it gets any target tag. Recall is hits out of 50; precision is hits out of all photos given that tag.
  Recall carries a 95% Wilson interval, because 50 photos per species is still a small sample.
- **Not tuned on this data.** The thresholds, prompts and label map were chosen earlier on a different, smaller set of my
  own photos and were not changed after seeing these results.

## Results

| Species | Photos | SpeciesNet alone: recall | + CLIP: recall | 95% interval (+ CLIP) | Precision, alone | Precision, + CLIP |
|---|---|---|---|---|---|---|
| fox | 50 | 74% | 74% | 60% to 84% | 100% | 95% |
| feral pig | 50 | 62% | 62% | 48% to 74% | 100% | 100% |
| cane toad | 50 | **0%** | **74%** | 60% to 84% | n/a | 97% |
| rabbit | 50 | 78% | 78% | 65% to 87% | 100% | 100% |
| cat | 50 | 76% | 76% | 63% to 86% | 97% | 97% |
| dog | 50 | 60% | 60% | 46% to 72% | 100% | 100% |
| **Macro average** | 300 | 58% | **71%** | | | |

Native animals: 120 photos, **0** wrongly given a target tag, with and without CLIP.

![Recall per species](../eval/results/recall.png)

![Confusion matrix](../eval/results/confusion.png)

## What it shows

1. **The second opinion does what it was built for, at a small cost.** SpeciesNet never named a cane toad (0 of 50). With
   CLIP the pipeline finds 37 of 50 (74%). Everything else is unchanged except 3 extra wrong tags in 300 target photos:
   two dog photos also tagged fox and one cat photo tagged cane toad (precision 95% for fox, 97% for cane toad). For
   the other four species the two variants gave identical answers.
2. **It rarely names the wrong thing; it misses animals.** Precision is 95% to 100%. Most misses are photos where the
   detector found no animal at all (fox 13 of 13 misses, cat 11 of 12, feral pig 16 of 19, cane toad 12 of 13, rabbit 10
   of 11, dog 13 of 20), typically small, partly hidden or poorly lit animals. The few wrong names are plausible
   neighbours: 6 dogs named dingo, 3 feral pigs named domestic cattle, 1 rabbit named cat, 1 cane toad named
   yellow-spotted monitor.
3. **No false alarms on native animals** (0 of 120). The geofence and the label map keep native species out of the target tags.

## Limits of this evaluation

- **50 photos per species** is still small: the intervals are wide (dog 46% to 72%), so differences of a few photos between
  species mean little. The 0% to 74% cane toad jump is far outside that noise; the other comparisons are not.
- **These are ordinary photos, not camera-trap frames.** They are often close-ups taken by people, so they are easier in
  framing than night-time trap images and harder in variety. Results on camera-trap data could differ in either direction.
- **Labels come from iNaturalist**, a community, and cats and dogs are not independently checked. A few labels may be wrong.
- **Photo-level, not box-level.** It checks which species were tagged, not that each box is in the right place or that
  counts are right (several animals in one photo). Counts need a person to mark the true number in every photo, which
  iNaturalist does not provide, so they are not scored.
- The lost-pet matching (colour, breed, embedding similarity) is not evaluated here.

## Reproduce it

```bash
pip install torch torchvision speciesnet transformers pillow matplotlib     # CPU is enough
python eval/fetch_dataset.py          # downloads the photos in manifest.csv (about 55 MB)
MODEL_DIR=<SpeciesNet 4.0.3a folder> CLIP_DIR=<clip-vit-base-patch32 folder> python eval/run_eval.py
python eval/score.py && python eval/plot_results.py
```

On four CPU cores it takes about 2.5 s per photo, so the full run of 420 photos is about 18 minutes. The models are downloaded as
described in the [runbook](RUNBOOK.md). Predictions for every photo are in
[`eval/results/predictions.json`](../eval/results/predictions.json).
