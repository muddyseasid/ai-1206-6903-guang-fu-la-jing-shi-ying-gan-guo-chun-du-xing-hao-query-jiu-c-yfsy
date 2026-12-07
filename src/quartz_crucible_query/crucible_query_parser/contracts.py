"""Data contracts for shop-floor quartz crucible query parsing and offset preservation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class TokenType(str, Enum):
    """Semantic classification of parsed crucible query tokens."""

    DIAMETER = "DIAMETER"
    HYDROXYL = "HYDROXYL"
    PURITY_TIER = "PURITY_TIER"
    BUBBLE_GRADE = "BUBBLE_GRADE"
    PROCESS_METHOD = "PROCESS_METHOD"
    SAND_SOURCE = "SAND_SOURCE"
    MODIFIER = "MODIFIER"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class CharSpan:
    """Inclusive-start, exclusive-end character interval in the original raw query."""

    orig_start: int
    orig_end: int

    def slice_from(self, raw_query: str) -> str:
        """Extract exact original substring covered by this character span."""
        return raw_query[self.orig_start : self.orig_end]


@dataclass(frozen=True)
class SpanToken:
    """Normalized token linked to its exact original raw string slice."""

    raw_text: str
    norm_text: str
    token_type: TokenType
    orig_start: int
    orig_end: int
    clean_start: int
    clean_end: int
    parsed_value: str | None = None
    unit: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize token fields into JSON-friendly dictionary."""
        data = asdict(self)
        data["token_type"] = self.token_type.value
        return data


@dataclass(frozen=True)
class DiameterMention:
    """One diameter occurrence in the query, anchored to the original raw slice."""

    raw_text: str
    value: str
    unit: str
    orig_start: int
    orig_end: int
    clean_start: int
    clean_end: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize a single diameter mention with offsets for conflict reporting."""
        return {
            "raw_text": self.raw_text,
            "value": self.value,
            "unit": self.unit,
            "orig_start": self.orig_start,
            "orig_end": self.orig_end,
            "clean_start": self.clean_start,
            "clean_end": self.clean_end,
        }


@dataclass(frozen=True)
class ParsedCrucibleQuery:
    """Structured parse output with char-level offset alignment and semantic hints."""

    raw_query: str
    cleaned_query: str
    char_offset_map: tuple[CharSpan, ...]
    tokens: tuple[SpanToken, ...]
    extracted_diameter_raw: str | None
    extracted_diameter_value: str | None
    extracted_diameter_unit: str | None
    extracted_purity_hints: tuple[str, ...]
    extracted_bubble_hints: tuple[str, ...]
    removed_invisible_count: int
    had_fullwidth: bool
    diameter_mentions: tuple[DiameterMention, ...] = ()
    extracted_process_hints: tuple[str, ...] = ()
    status_code: str = "OK"
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Convert parsed query into serializable report dictionary."""
        return {
            "raw_query": self.raw_query,
            "cleaned_query": self.cleaned_query,
            "tokens": [tok.to_dict() for tok in self.tokens],
            "extracted_diameter_raw": self.extracted_diameter_raw,
            "extracted_diameter_value": self.extracted_diameter_value,
            "extracted_diameter_unit": self.extracted_diameter_unit,
            "extracted_purity_hints": list(self.extracted_purity_hints),
            "extracted_bubble_hints": list(self.extracted_bubble_hints),
            "extracted_process_hints": list(self.extracted_process_hints),
            "diameter_mentions": [mention.to_dict() for mention in self.diameter_mentions],
            "removed_invisible_count": self.removed_invisible_count,
            "had_fullwidth": self.had_fullwidth,
            "status_code": self.status_code,
            "warnings": list(self.warnings),
        }
