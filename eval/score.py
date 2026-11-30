"""Score eval/results/predictions.json: per-species precision and recall for both variants, and a confusion matrix.

    python eval/score.py          # writes results/metrics.json and results/results.md

A photo counts as a hit for species X if X is among the tags the pipeline returned for it. A photo of a native
animal (kangaroo, emu, ...) should get no target tag at all, so any target tag on it is a false positive.
"""
import json
import math
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
RESULTS = HERE / "results"
TARGETS = ["fox", "feral pig", "cane toad", "rabbit", "cat", "dog"]
VARIANTS = {"speciesnet": "SpeciesNet alone", "full": "SpeciesNet + CLIP"}


def wilson(hits, n, z=1.96):
    """95% interval for a proportion; honest about small samples."""
    if n == 0:
        return (None, None)
    p = hits / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


def top_species(result):
    animals = result["animals"]
    return max(animals, key=lambda a: a.get("score", 0))["species"] if animals else None


def main():
    records = json.loads((RESULTS / "predictions.json").read_text())
    usable = [r for r in records if not r["failed"]]
    metrics = {"photos": len(records), "unreadable": len(records) - len(usable),
               "targets_per_class": {t: sum(1 for r in usable if r["expected"] == t) for t in TARGETS},
               "natives": sum(1 for r in usable if not r["expected"]), "variants": {}}
    for key in VARIANTS:
        per = {}
        for t in TARGETS:
            truth = [r for r in usable if r["expected"] == t]
            hits = sum(1 for r in truth if t in r[key]["tags"])
            false_pos = sum(1 for r in usable if r["expected"] != t and t in r[key]["tags"])
            precision = hits / (hits + false_pos) if hits + false_pos else None
            low, high = wilson(hits, len(truth))
            recall = hits / len(truth) if truth else None
            f1 = 2 * precision * recall / (precision + recall) if precision and recall else 0.0 if precision is not None else None
            per[t] = {"n": len(truth), "hits": hits, "false_positives": false_pos, "precision": precision,
                      "recall": recall, "recall_95ci": [low, high], "f1": f1}
        natives = [r for r in usable if not r["expected"]]
        alarms = sum(1 for r in natives if any(t in r[key]["tags"] for t in TARGETS))
        columns = TARGETS + ["other", "none"]
        rows = TARGETS + ["native"]
        matrix = {row: dict.fromkeys(columns, 0) for row in rows}
        for r in usable:
            truth = r["expected"] or "native"
            predicted = top_species(r[key])
            col = "none" if predicted is None else predicted if predicted in TARGETS else "other"
            matrix[truth][col] += 1
        macro_recall = sum(p["recall"] for p in per.values()) / len(per)
        metrics["variants"][key] = {"per_species": per, "native_false_alarms": alarms, "natives": len(natives),
                                    "macro_recall": macro_recall, "confusion": matrix}
    (RESULTS / "metrics.json").write_text(json.dumps(metrics, indent=1))

    pct = lambda v: "n/a" if v is None else f"{100 * v:.0f}%"  # noqa: E731
    lines = ["| Species | Photos | SpeciesNet: recall | + CLIP: recall | 95% interval (+ CLIP) | SpeciesNet: precision | + CLIP: precision |",
             "|---|---|---|---|---|---|---|"]
    for t in TARGETS:
        a, b = metrics["variants"]["speciesnet"]["per_species"][t], metrics["variants"]["full"]["per_species"][t]
        low, high = b["recall_95ci"]
        lines.append(f"| {t} | {a['n']} | {pct(a['recall'])} | {pct(b['recall'])} | {pct(low)} to {pct(high)} | "
                     f"{pct(a['precision'])} | {pct(b['precision'])} |")
    a, b = metrics["variants"]["speciesnet"], metrics["variants"]["full"]
    lines.append(f"| **Macro average** | {sum(metrics['targets_per_class'].values())} | {pct(a['macro_recall'])} | "
                 f"{pct(b['macro_recall'])} | | | |")
    lines += ["", f"Native animals (kangaroo, possum, wombat, echidna, emu, koala, tree frog, lace monitor): "
              f"{metrics['natives']} photos. Photos wrongly given a target tag: SpeciesNet alone "
              f"{a['native_false_alarms']}, with CLIP {b['native_false_alarms']}."]
    if metrics["unreadable"]:
        lines.append(f"{metrics['unreadable']} photos could not be read and are excluded.")
    (RESULTS / "results.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
