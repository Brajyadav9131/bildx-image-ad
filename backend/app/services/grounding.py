"""Deterministic grounding validation for generated ad copy.

The prompt asks the model to stay factual; this module *checks* it. It never
calls a model, so it is cheap, repeatable and unit-testable. Violations are fed
back to the model for a bounded repair (see pipeline.py); if repair fails the
generation fails with a clear message instead of shipping a risky claim.

Checks
- length:      headline <= 8 words, supporting text <= 20, CTA <= 4
- numbers:     every number in the copy appears in the product context
- qualifiers:  a number that is always hedged in the context ("up to 12 hours")
               must be hedged in the copy too
- risky terms: discounts, prices, certifications, awards, ratings, testimonials,
               guarantees, absolute/"-proof" claims, urgency - only allowed when
               the same term appears in the product context
- conditions:  a claim the context makes conditionally ("leakproof when locked")
               must keep its condition in the copy
- ledger:      each claim the model cites must quote a real product fact
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.models import CreativeCopy, ProductContext
from app.prompts.creative_copy import CTA_MAX_WORDS, HEADLINE_MAX_WORDS, SUPPORTING_MAX_WORDS

_NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "fifteen": "15",
    "twenty": "20", "thirty": "30", "forty": "40", "fifty": "50", "hundred": "100",
}
_HEDGES = ("up to", "as much as", "max", "maximum", "upto", "at most")
_CONDITION_MARKERS = ("when", "only", "if", "once", "while", "unless", "provided")

# (category, regex). A match is a violation unless the matched term also appears
# in the product context (e.g. a marketer may legitimately supply "BPA-free").
_RISKY_PATTERNS: list[tuple[str, str]] = [
    ("discount or offer", r"\b\d+\s?%\s?off\b|\bdiscount\w*|\bsale\b|\bcoupon\w*|\bpromo\w*|\bdeals?\b|\bbogo\b|\bsave\s+\d+"),
    ("free item or shipping", r"(?<![-\w])free\b(?!-)"),
    ("price", r"[$€£¥]\s?\d|\b\d+(?:[.,]\d+)?\s?(?:usd|eur|euros?|dollars?|gbp)\b|\bprice\w*\b|\bcheap\w*"),
    ("certification or approval", r"\bcertif\w*|\bapproved\b|\bfda\b|\biso\s?\d+|\bpatent\w*|\blab[- ]tested\b|\bclinical\w*|\bdermatolog\w*"),
    ("award or ranking", r"\baward\w*|#\s?1\b|\bnumber one\b|\bbest[- ]?sell\w*|\btop[- ]rated\b|\bworld'?s best\b|\bvoted\b"),
    ("rating or testimonial", r"\b\d(?:\.\d)?\s?(?:stars?|/5)\b|★|\breviews?\b|\btestimonial\w*|\bcustomers (?:love|say)\b|\bloved by\b|\bthousands of\b|\bmillions of\b"),
    ("guarantee or warranty", r"\bguarantee\w*|\bwarrant\w*|\blifetime\b|\bmoney[- ]back\b|\brisk[- ]free\b"),
    ("absolute performance claim", r"\b\w+-?proof\b|\bunbreakable\b|\bindestructible\b|\bforever\b|\b100\s?%|\ball[- ]day\b|\b24/7\b|\bround[- ]the[- ]clock\b|\bnever (?:leaks?|spills?|breaks?|fails?)\b|\bproven\b|\bscientifically\b"),
    ("material or safety claim", r"\b\w+-free\b|\bnon-?toxic\b|\beco[- ]friendly\b|\bsustainabl\w*|\brecycl\w*|\b(?:dishwasher|microwave|freezer|oven)[- ]safe\b"),
    ("urgency or scarcity", r"\blimited(?:[- ]time| edition| stock)\b|\btoday only\b|\bhurry\b|\blast chance\b|\bselling fast\b|\bwhile supplies last\b"),
]

_WORD = re.compile(r"[a-z0-9]+(?:[-'][a-z0-9]+)*")
_STOP = {"the", "a", "an", "and", "or", "of", "to", "for", "with", "is", "it", "in", "on", "your", "you", "be", "are"}

_UNIT_CANON = {
    "%": "percent", "pct": "percent", "percent": "percent",
    "h": "hour", "hr": "hour", "hrs": "hour", "hour": "hour", "hours": "hour",
    "d": "day", "day": "day", "days": "day",
    "wk": "week", "wks": "week", "week": "week", "weeks": "week",
    "yr": "year", "yrs": "year", "year": "year", "years": "year",
    "min": "minute", "mins": "minute", "minute": "minute", "minutes": "minute",
    "ml": "ml", "milliliter": "ml", "milliliters": "ml", "millilitre": "ml", "millilitres": "ml",
    "l": "liter", "liter": "liter", "liters": "liter", "litre": "liter", "litres": "liter",
    "oz": "oz", "ounce": "oz", "ounces": "oz",
    "g": "gram", "gram": "gram", "grams": "gram",
    "kg": "kg", "kilogram": "kg", "kilograms": "kg",
    "mm": "mm", "cm": "cm", "m": "m",
}
_UNIT_PATTERN = "|".join(sorted((re.escape(u) for u in _UNIT_CANON), key=len, reverse=True))
_NUMBER_UNIT_RE = re.compile(rf"(\d+(?:[.,]\d+)?)\s*[-]?\s*({_UNIT_PATTERN})(?![a-z0-9])", re.I)


def _number_units(text: str) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for num, unit in _NUMBER_UNIT_RE.findall(text.lower()):
        pairs.add((num.replace(",", "."), _UNIT_CANON[unit.lower()]))
    return pairs


def count_words(text: str) -> int:
    return sum(1 for token in text.split() if re.search(r"\w", token))


def _norm(text: str) -> str:
    text = text.lower().replace("’", "'").replace("‑", "-").replace("–", "-")
    return " ".join(_WORD.findall(text))


def _numbers(text: str) -> list[str]:
    lowered = text.lower()
    found = [n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", lowered)]
    for word, digit in _NUMBER_WORDS.items():
        if re.search(rf"\b{word}\b", lowered):
            found.append(digit)
    return found


def _hedge_tokens(text: str) -> list[str]:
    """Tokenise for hedge detection: splits '12-hour' into '12', 'hour'; maps 'twelve' -> '12'."""
    tokens = re.findall(r"\d+(?:[.,]\d+)?|[a-z]+", text.lower())
    return [_NUMBER_WORDS.get(t, t.replace(",", ".")) for t in tokens]


def _is_hedged(text: str, number: str) -> list[bool]:
    """For each occurrence of `number`, whether a hedge ('up to', ...) precedes it within 3 words."""
    tokens = _hedge_tokens(text)
    result = []
    for i, tok in enumerate(tokens):
        if tok == number:
            window = " ".join(tokens[max(0, i - 3): i])
            result.append(any(re.search(rf"\b{h}\b", window) for h in _HEDGES))
    return result


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class GroundingReport:
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def violations(self) -> list[str]:
        return [c.detail for c in self.checks if not c.passed]

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "checks": [{"name": c.name, "passed": c.passed, "detail": c.detail} for c in self.checks],
        }


def validate_copy(copy: CreativeCopy, ctx: ProductContext) -> GroundingReport:
    report = GroundingReport()
    corpus = ctx.facts_corpus()
    corpus_norm = _norm(corpus)
    ad_text = f"{copy.headline}\n{copy.supporting_text}\n{copy.cta}"
    ad_norm = _norm(ad_text)

    # 1. Length limits ---------------------------------------------------------
    for label, text, limit in (
        ("headline", copy.headline, HEADLINE_MAX_WORDS),
        ("supporting text", copy.supporting_text, SUPPORTING_MAX_WORDS),
        ("CTA", copy.cta, CTA_MAX_WORDS),
    ):
        words = count_words(text)
        report.checks.append(
            CheckResult(
                f"length:{label}",
                words <= limit,
                f"The {label} has {words} words; the limit is {limit}." if words > limit else f"{words}/{limit} words",
            )
        )

    # 2. Numbers & units must come from the context --------------------------
    corpus_numbers = set(_numbers(corpus))
    invented = sorted({n for n in _numbers(ad_text) if n not in corpus_numbers})
    corpus_units = _number_units(corpus)
    ad_units = _number_units(ad_text)
    bad_units = sorted(
        f"{num} {unit}" for num, unit in ad_units
        if num in corpus_numbers and (num, unit) not in corpus_units
    )
    number_errors: list[str] = []
    if invented:
        number_errors.append(f"The copy uses numbers that are not in the product facts: {', '.join(invented)}.")
    if bad_units:
        number_errors.append(
            f"The copy changes the unit for numbers from the product facts: {', '.join(bad_units)}."
        )
    report.checks.append(
        CheckResult(
            "numbers",
            not number_errors,
            " ".join(number_errors) if number_errors else "All numbers come from the product facts.",
        )
    )

    # 3. Qualifiers ("up to") must be preserved ----------------------------------
    dropped = []
    for number in sorted(set(_numbers(ad_text)) & corpus_numbers):
        ctx_hedges = _is_hedged(corpus, number)
        ad_hedges = _is_hedged(ad_text, number)
        if ctx_hedges and all(ctx_hedges) and ad_hedges and not all(ad_hedges):
            dropped.append(number)
    report.checks.append(
        CheckResult(
            "qualifiers",
            not dropped,
            "Keep the qualifier from the product facts (e.g. 'up to') before: " + ", ".join(dropped) + "."
            if dropped
            else "Qualified claims keep their qualifiers.",
        )
    )

    # 4. Risky claim categories -------------------------------------------------
    risky: list[str] = []
    lowered_ad = ad_text.lower()
    lowered_corpus = corpus.lower()
    corpus_compact = corpus_norm.replace("-", " ").replace(" ", "")
    for category, pattern in _RISKY_PATTERNS:
        for match in re.finditer(pattern, lowered_ad):
            term = match.group(0).strip()
            term_norm = _norm(term)
            if term and term_norm and term_norm in corpus_norm:
                continue
            if term and term in lowered_corpus:
                continue
            if term_norm and term_norm.replace("-", "").replace(" ", "") in corpus_compact:
                continue
            risky.append(f"'{term}' ({category})")
    report.checks.append(
        CheckResult(
            "unsupported_claims",
            not risky,
            "The copy makes claims that are not in the product facts: " + "; ".join(risky) + "."
            if risky
            else "No invented discounts, certifications, testimonials or guarantees.",
        )
    )

    # 5. Conditional claims keep their condition ---------------------------------
    unconditioned = []
    ad_compact = ad_norm.replace("-", "")
    for sentence in re.split(r"(?<=[.!?;])\s+|\n", corpus):
        s_norm = _norm(sentence)
        markers = [m for m in _CONDITION_MARKERS if re.search(rf"\b{m}\b", s_norm)]
        if not markers:
            continue
        claim_terms = set(re.findall(r"\b\w+-?proof\b|\b(?:dishwasher|microwave|freezer|oven)[- ]safe\b", s_norm))
        marker = re.search(r"\b(?:" + "|".join(markers) + r")\b", s_norm)
        condition_words = {
            w for w in s_norm[marker.end():].split() if w not in _STOP and w not in _CONDITION_MARKERS
        } if marker else set()
        for term in claim_terms:
            term_compact = term.replace("-", "")
            if term not in ad_norm and term_compact not in ad_compact:
                continue
            has_marker = any(re.search(rf"\b{m}\b", ad_norm) for m in _CONDITION_MARKERS)
            has_condition_word = any(
                re.search(rf"\b{re.escape(w)}\b", ad_norm) for w in condition_words - {term, term_compact}
            )
            if not (has_marker and has_condition_word):
                unconditioned.append(f"'{term}' must keep its condition ('{sentence.strip()}')")
    report.checks.append(
        CheckResult(
            "conditional_claims",
            not unconditioned,
            "; ".join(unconditioned) + "." if unconditioned else "Conditional claims keep their conditions.",
        )
    )

    # 6. Claims ledger quotes real facts ----------------------------------------
    bad_sources = []
    for claim in copy.claims:
        source_norm = _norm(claim.source)
        if not source_norm:
            continue
        if source_norm in corpus_norm:
            continue
        content = [w for w in source_norm.split() if w not in _STOP]
        if content and all(re.search(rf"\b{re.escape(w)}\b", corpus_norm) for w in content):
            continue
        bad_sources.append(claim.source)
    report.checks.append(
        CheckResult(
            "claims_ledger",
            not bad_sources,
            "These cited sources are not in the product facts: " + "; ".join(f"'{s}'" for s in bad_sources) + "."
            if bad_sources
            else f"{len(copy.claims)} cited claim(s) trace back to the product facts.",
        )
    )
    return report
