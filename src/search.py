"""Company search.

1. companies.json: exact symbol, exact name, symbol without suffix, close fuzzy
   match (fast, no API calls)
2. Online search across data providers, for any listed stock worldwide
3. A looser fuzzy match in companies.json, as a last resort

Fuse.js is replaced by rapidfuzz. rapidfuzz returns a similarity from 0 to 100,
so it is converted to a Fuse-style score where 0 is a perfect match and 1 is no
match at all, and the thresholds below keep the same meaning as the JS version.
"""

import json
import os

from rapidfuzz import fuzz

from .market import split_symbol
from .providers import search_online

_HERE = os.path.dirname(os.path.abspath(__file__))
_COMPANIES_PATH = os.path.join(_HERE, "..", "companies.json")

with open(_COMPANIES_PATH, encoding="utf-8") as f:
    companies = json.load(f)

company_count = len(companies)

# At or below CONFIDENT_SCORE the local match is used without searching online.
# If online search finds nothing, a local match up to FALLBACK_SCORE is still offered.
# Typing suggestions only show local matches up to SUGGEST_SCORE.
CONFIDENT_SCORE = 0.15
FALLBACK_SCORE = 0.45
SUGGEST_SCORE = 0.30

# Weighted the same way Fuse was: symbol 0.4, name 0.6.
SYMBOL_WEIGHT = 0.4
NAME_WEIGHT = 0.6


def to_result(company, source):
    return {"symbol": company["symbol"], "name": company["name"], "source": source}


def _score(query, company):
    """Fuse-style score: 0 is perfect, 1 is no match."""
    q = query.lower()
    symbol_sim = max(
        fuzz.WRatio(q, company["symbol"].lower()),
        fuzz.WRatio(q, split_symbol(company["symbol"])[0].lower()),
    )
    name_sim = fuzz.WRatio(q, company["name"].lower())
    # Fuse scores the best-matching field rather than a flat average, so take the
    # stronger of the two and let the weights break ties between them.
    best = max(symbol_sim * (SYMBOL_WEIGHT + 0.55), name_sim * (NAME_WEIGHT + 0.35))
    return max(0.0, 1 - best / 100)


def search_local(query, limit=6):
    """Return [(company, score)] sorted best first."""
    q = str(query or "").strip()
    if not q:
        return []
    scored = [(c, _score(q, c)) for c in companies]
    scored.sort(key=lambda pair: pair[1])
    return scored[:limit]


def find_exact_local(query):
    upper = query.upper()

    by_symbol = next((c for c in companies if c["symbol"].upper() == upper), None)
    if by_symbol:
        return by_symbol, []

    by_name = next((c for c in companies if c["name"].upper() == upper), None)
    if by_name:
        return by_name, []

    # "RELIANCE" -> RELIANCE.NS, "BARC" -> BARC.L
    by_base = []
    for c in companies:
        base, suffix = split_symbol(c["symbol"])
        if suffix and base == upper:
            by_base.append(c)
    if by_base:
        return by_base[0], by_base[1:]

    return None


def resolve(query):
    q = str(query or "").strip()
    if not q:
        return None

    exact = find_exact_local(q)
    if exact:
        company, others = exact
        return {
            "company": to_result(company, "local"),
            "matchType": "exact",
            "alternatives": [to_result(c, "local") for c in others],
        }

    local = search_local(q, 5)
    if local and local[0][1] <= CONFIDENT_SCORE:
        return {
            "company": to_result(local[0][0], "local"),
            "matchType": "fuzzy",
            "alternatives": [to_result(c, "local") for c, _ in local[1:]],
        }

    online = search_online(q)
    if online["results"]:
        upper = q.upper()
        results = online["results"]
        best = (
            next((r for r in results if r["symbol"] == upper), None)
            or next((r for r in results if split_symbol(r["symbol"])[0] == upper), None)
            or results[0]
        )
        is_exact = best["symbol"] == upper or split_symbol(best["symbol"])[0] == upper
        return {
            "company": to_result(best, online["source"]),
            "matchType": "exact" if is_exact else "online",
            "alternatives": [to_result(r, online["source"]) for r in results if r is not best][:4],
        }

    if local and local[0][1] <= FALLBACK_SCORE:
        return {
            "company": to_result(local[0][0], "local"),
            "matchType": "fuzzy",
            "alternatives": [to_result(c, "local") for c, _ in local[1:]],
        }
    return None


def suggest(query, limit=6):
    """Suggestions while typing: local list first, online only if the local list has few matches."""
    q = str(query or "").strip()
    if len(q) < 2:
        return []

    local = [to_result(c, "local") for c, score in search_local(q, limit) if score <= SUGGEST_SCORE]
    if len(local) >= 3 or len(q) < 3:
        return local

    online = search_online(q)
    seen = {r["symbol"] for r in local}
    extra = [to_result(r, online["source"]) for r in online["results"] if r["symbol"] not in seen]
    return (local + extra)[:limit]