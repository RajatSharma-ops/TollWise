from difflib import SequenceMatcher
import re
from typing import Set


_NOISE_WORDS = {
    "toll",
    "plaza",
    "fee",
    "gate",
    "tp",
    "main",
    "close",
    "closed",
    "loop",
    "expressway",
    "highway",
}


def normalize_plaza_name(name: str) -> str:
    """
    Normalizes a toll plaza name for exact matching.

    Steps:
    1. Lowercase string
    2. Remove punctuation
    3. Strip common toll/plaza keywords
    4. Collapse multiple whitespaces and strip
    """
    if not name:
        return ""

    text = name.lower()

    # Remove punctuation characters (e.g. hyphens, dots, commas, apostrophes)
    text = re.sub(r"[^\w\s]", " ", text)

    keywords = [
        "toll plaza",
        "fee plaza",
        "toll gate",
        "toll-plaza",
        "fee-plaza",
        "close loop toll",
        "close loop",
        "toll",
        "plaza",
        "tp",
    ]
    for kw in keywords:
        text = re.sub(r"\b" + re.escape(kw) + r"\b", "", text)

    normalized = re.sub(r"\s+", " ", text).strip()
    return normalized


def extract_plaza_tokens(name: str) -> Set[str]:
    """
    Extracts meaningful lowercase tokens from a toll plaza name for secondary validation.
    """
    if not name:
        return set()
    cleaned = re.sub(r"[^\w\s]", " ", name.lower())
    return {tok for tok in cleaned.split() if len(tok) >= 2 and tok not in _NOISE_WORDS}


def compute_name_similarity(name_a: str, name_b: str) -> float:
    """
    Computes a [0.0, 1.0] similarity score between two plaza names using
    normalized string similarity and token overlap/containment.
    """
    norm_a = normalize_plaza_name(name_a)
    norm_b = normalize_plaza_name(name_b)
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0

    tokens_a = extract_plaza_tokens(name_a)
    tokens_b = extract_plaza_tokens(name_b)
    if tokens_a and tokens_b:
        intersection = tokens_a & tokens_b
        containment = len(intersection) / min(len(tokens_a), len(tokens_b))
        jaccard = len(intersection) / len(tokens_a | tokens_b)
        token_score = 0.65 * containment + 0.35 * jaccard
    else:
        token_score = 0.0

    seq_score = SequenceMatcher(None, norm_a, norm_b).ratio()
    return round(max(token_score, seq_score), 4)
