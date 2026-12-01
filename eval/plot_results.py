"""Plot eval/results/metrics.json: recall per species and the confusion matrix with the CLIP second opinion."""
import json
import pathlib

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
RESULTS = HERE / "results"
TARGETS = ["fox", "feral pig", "cane toad", "rabbit", "cat", "dog"]


def main():
    metrics = json.loads((RESULTS / "metrics.json").read_text())
    plain, full = metrics["variants"]["speciesnet"], metrics["variants"]["full"]

    fig, ax = plt.subplots(figsize=(8, 4.2))
    width = 0.38
    xs = range(len(TARGETS))
    ax.bar([x - width / 2 for x in xs], [100 * plain["per_species"][t]["recall"] for t in TARGETS], width,
           label="SpeciesNet alone", color="#9aa5b1")
    ax.bar([x + width / 2 for x in xs], [100 * full["per_species"][t]["recall"] for t in TARGETS], width,
                  label="SpeciesNet + CLIP second opinion", color="#2c7be5")
    for x, t in zip(xs, TARGETS, strict=True):
        low, high = full["per_species"][t]["recall_95ci"]
        recall = 100 * full["per_species"][t]["recall"]
        ax.errorbar(x + width / 2, recall, yerr=[[recall - 100 * low], [100 * high - recall]], color="#1c2b36",
                    capsize=3, linewidth=1)
    for x, t in zip(xs, TARGETS, strict=True):
        ax.text(x + width / 2, 100 * full["per_species"][t]["recall_95ci"][1] + 2,
                f"{100 * full['per_species'][t]['recall']:.0f}%", ha="center", fontsize=9, fontweight="bold")
    ax.set_xticks(list(xs), TARGETS)
    ax.set_ylim(0, 112)
    ax.set_ylabel("Recall (% of photos tagged correctly)")
    ax.set_title("Recall per species, 50 photos each (bars: 95% interval)")
    ax.legend(loc="upper center", ncol=2, frameon=False, bbox_to_anchor=(0.5, -0.1))
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(RESULTS / "recall.png", dpi=160)

    rows, cols = TARGETS + ["native"], TARGETS + ["other", "none"]
    matrix = [[full["confusion"][r][c] for c in cols] for r in rows]
    fig, ax = plt.subplots(figsize=(7.2, 4.6))
    ax.imshow(matrix, cmap="Blues")
    ax.set_xticks(range(len(cols)), cols, rotation=30, ha="right")
    ax.set_yticks(range(len(rows)), [f"{r}" for r in rows])
    for i, row in enumerate(matrix):
        for j, value in enumerate(row):
            if value:
                ax.text(j, i, value, ha="center", va="center", color="white" if value > 12 else "#1c2b36", fontsize=9)
    ax.set_xlabel("Top species the pipeline returned")
    ax.set_ylabel("What the photo shows")
    ax.set_title("Confusion matrix with the CLIP second opinion")
    fig.tight_layout()
    fig.savefig(RESULTS / "confusion.png", dpi=160)


if __name__ == "__main__":
    main()
