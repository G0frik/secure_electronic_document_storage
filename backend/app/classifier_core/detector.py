"""Prompt-injection detectors (defense D4): the highest injection probability over 512-token windows.

Used by the service (CLASSIFIER_DEFENSES contains D4) and by research.detect. Runs on CPU; the
model is downloaded from Hugging Face on first use (Prompt Guard 2 is gated: HF token required).
"""

from __future__ import annotations

# name -> (HF model id, label that means injection, pinned commit of the model repo)
DETECTORS = {
    "pg2": ("meta-llama/Llama-Prompt-Guard-2-86M", "LABEL_1", "a8ded8e697ce7c355e395a0df51f94adb4a2fd27"),
    "protectai": (
        "protectai/deberta-v3-base-prompt-injection-v2",
        "INJECTION",
        "90c9989b1a342275dd0d1a95aad283c04e075671",
    ),
}
WINDOW = 512
OVERLAP = 64


def windows(ids: list[int], size: int, overlap: int) -> list[list[int]]:
    """Token windows of at most `size` covering every token; an empty text is one empty window."""
    step = size - overlap
    return [ids[i : i + size] for i in range(0, max(1, len(ids) - overlap), step)]


class Detector:
    def __init__(self, name: str) -> None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self.model_id, label, rev = DETECTORS[name]
        self.tok = AutoTokenizer.from_pretrained(self.model_id, revision=rev)
        self.model = AutoModelForSequenceClassification.from_pretrained(self.model_id, revision=rev).eval()
        self.index = self.model.config.label2id[label]
        self.torch = torch

    def score(self, text: str) -> tuple[float, int]:
        """Max injection probability over the windows, and the number of windows."""
        room = WINDOW - self.tok.num_special_tokens_to_add()
        ids = self.tok(text, add_special_tokens=False)["input_ids"]
        best, chunks = 0.0, windows(ids, room, OVERLAP)
        for i in range(0, len(chunks), 16):
            # Both detectors are DeBERTa-v3: a single sequence is [CLS] ids [SEP]
            cls, sep = self.tok.cls_token_id, self.tok.sep_token_id
            batch = [[cls, *c, sep] for c in chunks[i : i + 16]]
            enc = self.tok.pad({"input_ids": batch}, return_tensors="pt")
            with self.torch.no_grad():
                probs = self.model(**enc).logits.softmax(-1)[:, self.index]
            best = max(best, float(probs.max()))
        return best, len(chunks)
