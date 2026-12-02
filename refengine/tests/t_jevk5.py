"""Smoke test (needs ollama with the configured models): JevK5 decision quality/speed on a citation-support example, and embedding speed."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from llm import embed, jevk5_decide  # noqa: E402

OPTS = [("supports", "the paper claim directly supports the thesis statement"),
        ("contradicts", "the paper claim contradicts the thesis statement"),
        ("related", "same topic, but neither supports nor contradicts it"),
        ("irrelevant", "unrelated topic")]
CRIT = "How does the paper claim relate to the thesis statement, i.e. could the paper be cited for it?"
ST = "Suspended monolayer graphene reaches a room-temperature electron mobility above 100 000 cm^2/Vs."
CASES = {  # made-up passages for a smoke test
    "sup": "We measure an electron mobility of 120 000 cm^2/Vs at 300 K in suspended single-layer graphene devices.",
    "con": "Even when suspended, monolayer graphene did not exceed 20 000 cm^2/Vs at room temperature.",
    "rel": "We describe a transfer method for placing graphene flakes on hexagonal boron nitride.",
    "irr": "Bose-Einstein condensates form below a critical temperature in dilute atomic gases.",
}
for k, c in CASES.items():
    t = time.time()
    p = jevk5_decide({"thesis_statement": ST, "paper_claim": c}, CRIT, OPTS)
    print(k, {a: round(b, 2) for a, b in p.items()}, f"{time.time() - t:.2f}s")
t = time.time()
e = embed([f"test sentence number {i} about two-dimensional materials" for i in range(64)])
print("embed 64:", len(e[0]), f"{time.time() - t:.2f}s")
