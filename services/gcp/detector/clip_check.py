"""Zero-shot CLIP on a detection crop: species second opinion and pet descriptions.

SpeciesNet has only ~100 training images of cane toads and labels them "animal",
"reptile" or even "yellow-spotted monitor"; CLIP, asked to choose between short text
descriptions, recognises them reliably. For cats and dogs CLIP also names the colour and
breed and returns an image embedding, which the lost-pet search compares. The model
folder comes from CLIP_DIR.
"""
import base64
import os
import threading

_lock = threading.Lock()
_clip = None


def get_clip(path=None):
    global _clip
    with _lock:
        if _clip is None:
            from transformers import CLIPModel, CLIPProcessor  # heavy import, kept out of tests
            path = path or os.environ["CLIP_DIR"]
            _clip = (CLIPModel.from_pretrained(path).eval(), CLIPProcessor.from_pretrained(path))
    return _clip


def crop(image, bbox):
    """Cut out a SpeciesNet box ([x, y, width, height], relative) from a PIL image."""
    width, height = image.size
    x, y, w, h = bbox
    box = (int(x * width), int(y * height), int((x + w) * width), int((y + h) * height))
    return image.crop(box)


def score(image, prompts):
    """Probability of each label: {"cane toad": 0.93, "frog": 0.02, ...}."""
    import torch
    model, processor = get_clip()
    with torch.no_grad():
        inputs = processor(text=list(prompts.values()), images=image, return_tensors="pt", padding=True)
        probabilities = model(**inputs).logits_per_image.softmax(dim=-1)[0]
    return {label: float(p) for label, p in zip(prompts, probabilities, strict=True)}


def describe(image, groups):
    """One CLIP pass over all prompts: per-group probabilities and the image embedding.

    `groups` is {"colour": {"ginger": "a photo of a ginger cat", ...}, "breed": {...}};
    each group is a separate choice, so probabilities are normalised within it.
    """
    import torch
    model, processor = get_clip()
    labels = [(group, label) for group, prompts in groups.items() for label in prompts]
    texts = [groups[group][label] for group, label in labels]
    with torch.no_grad():
        output = model(**processor(text=texts, images=image, return_tensors="pt", padding=True))
    logits = output.logits_per_image[0]
    scores = {}
    for group in groups:
        index = [n for n, (g, _) in enumerate(labels) if g == group]
        probabilities = logits[index].softmax(dim=-1)
        scores[group] = {labels[i][1]: float(p) for i, p in zip(index, probabilities, strict=True)}
    return scores, encode_embedding(output.image_embeds[0].tolist())


def encode_embedding(vector):
    """Unit-length float vector -> base64 of little-endian float16 (512 dims -> 1 KB)."""
    import numpy as np
    return base64.b64encode(np.asarray(vector, dtype="<f2").tobytes()).decode()
