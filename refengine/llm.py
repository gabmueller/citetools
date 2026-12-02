"""Local model backends via ollama: JevK5 decisions (logprob based), qwen3 generation, qwen3 embeddings."""
from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from citetools_config import CFG  # noqa: E402

OLLAMA = os.environ.get("OLLAMA_URL", CFG.get("ollama.url"))
JUDGE_MODEL = CFG.get("ollama.judge_model")
GEN_MODEL = CFG.get("ollama.generate_model")
EMBED_MODEL = CFG.get("ollama.embed_model")
_client = httpx.Client(timeout=600)

JEV_SYSTEM = ("Apply the supplied criterion to the supplied evidence. Choose exactly one listed option. "
              "Respond with only its uppercase letter, with no explanation or reasoning.")


def jevk5_decide(evidence: dict, criterion: str, options: list[tuple[str, str]],
                 model: str = JUDGE_MODEL, T: float = 1.22) -> dict[str, float]:
    """Return a calibrated probability per option key (logprobs of the option letters, temperature T)."""
    letters = "ABCDEFGHIJKLMNOP"[:len(options)]
    user = json.dumps({
        "evidence": evidence,
        "criterion": criterion,
        "options": [{"letter": l, "description": f"{k}: {m}"} for l, (k, m) in zip(letters, options)],
    }, ensure_ascii=False).replace("<|", "< |").replace("|>", "| >")
    prompt = (f"<|im_start|>system\n{JEV_SYSTEM}<|im_end|>\n"
              f"<|im_start|>user\n{user}<|im_end|>\n"
              f"<|im_start|>assistant\n<think>\n\n</think>\n\n")
    body = {"model": model, "prompt": prompt, "raw": True, "stream": False, "logprobs": True, "top_logprobs": 10,
            "options": {"temperature": 0, "num_predict": 1}}
    top = _client.post(f"{OLLAMA}/api/generate", json=body).json()["logprobs"][0]["top_logprobs"]
    lp: dict[str, float] = {}
    for t in top:
        tok = t["token"].strip()
        if tok in letters and tok not in lp:
            lp[tok] = t["logprob"]
    scores = {l: math.exp(lp.get(l, -30.0) / T) for l in letters}
    z = sum(scores.values())
    return {k: scores[l] / z for l, (k, _) in zip(letters, options)}


def generate(prompt: str, model: str = GEN_MODEL, fmt: dict | str | None = None, num_ctx: int = 16384,
             temperature: float = 0.1, num_predict: int = 4096) -> str:
    body = {"model": model, "prompt": prompt, "stream": False, "think": False,
            "options": {"temperature": temperature, "num_ctx": num_ctx, "num_predict": num_predict}}
    if fmt is not None:
        body["format"] = fmt
    return _client.post(f"{OLLAMA}/api/generate", json=body).json().get("response", "")


def embed(texts: list[str], model: str = EMBED_MODEL) -> list[list[float]]:
    r = _client.post(f"{OLLAMA}/api/embed", json={"model": model, "input": texts, "truncate": True})
    return r.json()["embeddings"]
