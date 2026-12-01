"""Lightweight offline semantic similarity ranking for memories and documents."""

from collections import Counter
import math
import re
from typing import Any, Sequence


_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "that",
        "the",
        "their",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
    }
)


def _stem_token(token: str) -> str:
    """Apply conservative English suffix stripping so related word forms match."""
    for suffix in ("ation", "ment", "ness", "ing", "edly", "ies", "ied", "ed", "es", "ly", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            if suffix in ("ies", "ied"):
                return token[: -len(suffix)] + "y"
            return token[: -len(suffix)]
    return token


def _extract_features(text: str) -> Counter[str]:
    words = [
        word
        for word in re.findall(r"[a-z0-9]+", text.lower())
        if len(word) >= 2 and word not in _STOPWORDS
    ]
    features: Counter[str] = Counter()
    for word in words:
        stemmed = _stem_token(word)
        features[f"w:{word}"] += 1.4
        features[f"s:{stemmed}"] += 1.2
        padded = f" {stemmed} "
        if len(padded) >= 4:
            for idx in range(len(padded) - 2):
                features[f"g:{padded[idx : idx + 3]}"] += 0.35
    return features


def score_documents(
    query: str,
    documents: Sequence[dict[str, Any]],
    *,
    text_key: str = "content",
    min_score: float = 0.08,
) -> list[tuple[dict[str, Any], float]]:
    """Return ``(doc, similarity_score)`` sorted from highest to lowest semantic match."""
    if not isinstance(query, str) or not query.strip() or not documents:
        return []

    query_features = _extract_features(query)
    if not query_features:
        return []

    normalized_query = " ".join(query.lower().split())
    query_words = [
        _stem_token(w)
        for w in re.findall(r"[a-z0-9]+", normalized_query)
        if len(w) >= 2 and w not in _STOPWORDS
    ]

    doc_features_list = [_extract_features(str(doc.get(text_key, ""))) for doc in documents]
    doc_count = len(documents)
    doc_freq: Counter[str] = Counter()
    for feat in doc_features_list:
        for key in feat:
            doc_freq[key] += 1

    def idf(term: str) -> float:
        df = doc_freq.get(term, 0)
        return math.log((doc_count + 1.5) / (df + 0.5)) + 1.0

    q_weighted = {term: weight * idf(term) for term, weight in query_features.items()}
    q_norm = math.sqrt(sum(val * val for val in q_weighted.values()))
    if q_norm <= 0:
        return []

    scored: list[tuple[dict[str, Any], float]] = []
    for doc, d_feats in zip(documents, doc_features_list):
        if not d_feats:
            continue
        d_weighted = {term: weight * idf(term) for term, weight in d_feats.items()}
        d_norm = math.sqrt(sum(val * val for val in d_weighted.values()))
        if d_norm <= 0:
            continue

        dot = sum(q_val * d_weighted[term] for term, q_val in q_weighted.items() if term in d_weighted)
        cosine = dot / (q_norm * d_norm)

        raw_text = str(doc.get(text_key, "")).lower()
        phrase_bonus = 0.18 if len(normalized_query) >= 4 and normalized_query in raw_text else 0.0
        stem_overlap = 0.0
        if query_words:
            matched_stems = sum(1 for st in query_words if f"s:{st}" in d_feats)
            stem_overlap = 0.25 * (matched_stems / len(query_words))

        total = cosine + phrase_bonus + stem_overlap
        if total >= min_score:
            scored.append((doc, round(float(total), 4)))

    scored.sort(key=lambda item: item[1], reverse=True)
    return scored


def rank_documents(
    query: str,
    documents: Sequence[dict[str, Any]],
    *,
    text_key: str = "content",
    limit: int = 5,
    min_score: float = 0.08,
) -> list[dict[str, Any]]:
    """Return top matching shallow copies annotated with ``score``."""
    ranked: list[dict[str, Any]] = []
    for doc, score in score_documents(query, documents, text_key=text_key, min_score=min_score)[: max(1, limit)]:
        item = dict(doc)
        item["score"] = score
        ranked.append(item)
    return ranked
