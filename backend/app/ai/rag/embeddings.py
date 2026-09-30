"""Text embeddings for the policy index.

`HashingEmbedder` (default) needs no model download or API: HR vocabulary is normalised
(e.g. "carry over" / "rollover" -> carryforward, "PTO" / "vacation" -> annual), then unigrams and
bigrams are feature-hashed into a fixed-size, L2-normalised vector. The corpus is a few dozen
policy sections, so this plus keyword scoring retrieves reliably and deterministically.
`FastEmbedEmbedder` uses a local ONNX sentence model when `fastembed` is installed.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from typing import Protocol

STOPWORDS = set(
    "a an the and or of to in on for at by with from is are was were be been being it its this that these those i me my "
    "we our you your he she they them their can could may might will would shall should do does did have has had not no "
    "yes if then than so as what which who whom how when where why all any each some such into about over under up down "
    "out off again further once here there more most other only own same too very just also am please want like get many much tell know".split()
)
PHRASES = [
    (r"\bcarr(?:y|ied|ies|ying)[\s-]*(?:forward|over)\b", " carryforward "),
    (r"\broll[\s-]*over\b", " carryforward "),
    (r"\bwork(?:ing)?[\s-]*from[\s-]*home\b", " wfh "),
    (r"\btime[\s-]*off\b|\bday[\s-]*off\b|\bdays[\s-]*off\b", " leave "),
    (r"\bpublic holidays?\b|\bbank holidays?\b", " holiday "),
    (r"\bhalf[\s-]*days?\b", " halfday "),
    (r"\bin[\s-]*advance\b|\badvance notice\b", " notice "),
    (r"\bback[\s-]*dated?\b|\bretrospective(?:ly)?\b|\bafter the absence\b", " retrospective "),
    (r"\bmedical certificate\b|\bdoctor'?s note\b", " certificate "),
]
SYNONYMS = {
    "vacation": "annual", "pto": "annual", "earned": "annual", "privilege": "annual", "holidays": "holiday",
    "medical": "sick", "illness": "sick", "ill": "sick", "unwell": "sick", "sickness": "sick",
    "maternal": "maternity", "pregnancy": "maternity", "pregnant": "maternity", "childbirth": "maternity",
    "paternal": "paternity", "father": "paternity", "dad": "paternity",
    "miluim": "reserve", "idf": "reserve", "encashment": "encash", "cash": "encash",
    "lapses": "lapse", "lapsed": "lapse", "expire": "lapse", "expires": "lapse",
    "consecutive": "consecutive", "continuous": "consecutive", "row": "consecutive",
    "leaves": "leave", "cl": "casual", "sl": "sick", "el": "annual", "pl": "annual",
    "weekends": "weekend", "saturday": "weekend", "sunday": "weekend", "friday": "weekend",
    "unused": "unused", "remaining": "unused", "leftover": "unused", "balance": "balance",
}


_SUFFIXES = ("ements", "ement", "ments", "ment", "ations", "ation", "ings", "ing", "ies", "ied", "ed", "als", "al", "es", "s")


def stem(w: str) -> str:
    """A deliberately crude, consistent stemmer: approve/approved/approval -> approv, entitled/entitlement -> entitl."""
    if len(w) <= 3 or w.isdigit():
        return w
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= (3 if suf == "s" else 4) and not (suf == "s" and w.endswith("ss")):
            w = w[: -len(suf)] + ("y" if suf in ("ies", "ied") else "")
            break
    return w[:-1] if len(w) > 4 and w.endswith("e") else w


def tokens(text: str) -> list[str]:
    t = text.lower()
    for pattern, repl in PHRASES:
        t = re.sub(pattern, repl, t)
    out = []
    for w in re.findall(r"[a-z0-9]+", t):
        if w in STOPWORDS or len(w) < 2:
            continue
        out.append(stem(SYNONYMS.get(w, w)))
    return out


class Embedder(Protocol):
    name: str
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashingEmbedder:
    name = "hashing-v2"  # bump when tokenisation changes, so stored indexes rebuild
    dim = 768

    def _vector(self, text: str) -> list[float]:
        toks = tokens(text)
        vec = [0.0] * self.dim

        def add(feature: str, weight: float) -> None:
            h = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=8).digest(), "little")
            vec[h % self.dim] += weight if (h >> 63) & 1 else -weight

        for feat, tf in Counter(toks).items():
            add(feat, 1 + math.log(tf))
        for feat, tf in Counter(f"{a}_{b}" for a, b in zip(toks, toks[1:])).items():
            add(feat, 0.5 * (1 + math.log(tf)))
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]


class FastEmbedEmbedder:
    """Local sentence embeddings (BAAI/bge-small-en-v1.5) via the optional `fastembed` package."""

    name = "fastembed-bge-small-en-v1.5"
    dim = 384

    def __init__(self):
        from fastembed import TextEmbedding  # optional dependency

        self._model = TextEmbedding("BAAI/bge-small-en-v1.5")

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self._model.embed(texts)]


def get_embedder(kind: str) -> Embedder:
    return FastEmbedEmbedder() if kind == "fastembed" else HashingEmbedder()


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))
