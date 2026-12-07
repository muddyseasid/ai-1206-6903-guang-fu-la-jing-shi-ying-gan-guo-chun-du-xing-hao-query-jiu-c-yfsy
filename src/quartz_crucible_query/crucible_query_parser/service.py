"""Query cleaning, NFKC width normalization, invisible char stripping, and exact offset restoration."""

from __future__ import annotations

import re
import unicodedata

from quartz_crucible_query.crucible_query_parser.contracts import (
    CharSpan,
    DiameterMention,
    ParsedCrucibleQuery,
    SpanToken,
    TokenType,
)

_INVISIBLE_CODEPOINTS = frozenset({
    "\ufeff",
    "\u200b",
    "\u200c",
    "\u200d",
    "\u200e",
    "\u200f",
    "\u2060",
    "\u00ad",
    "\u180e",
})

_QUOTE_REPLACEMENTS = {
    "″": '"',
    "”": '"',
    "“": '"',
    "＇": "'",
    "′": "'",
}

_DIAMETER_PATTERN = re.compile(
    r"(?P<val>\d+(?:\.\d+)?)\s*(?P<unit>英寸|inch(?:es)?|in|mm|毫米|寸|\"|')",
    re.IGNORECASE,
)
_PPM_PATTERN = re.compile(r"(?:<=|<|≤)?\s*(\d+(?:\.\d+)?)\s*ppm", re.IGNORECASE)

_DOMAIN_PHRASES: tuple[tuple[str, TokenType, str], ...] = (
    ("SYN-ULOH", TokenType.PURITY_TIER, "SYN-ULOH"),
    ("SYN-LOH", TokenType.PURITY_TIER, "SYN-LOH"),
    ("SYN-STD", TokenType.PURITY_TIER, "SYN-STD"),
    ("NAT-HP", TokenType.PURITY_TIER, "NAT-HP"),
    ("NAT-STD", TokenType.PURITY_TIER, "NAT-STD"),
    ("超低羟基", TokenType.HYDROXYL, "超低羟基"),
    ("免羟基砂", TokenType.HYDROXYL, "免羟基砂"),
    ("免羟基", TokenType.HYDROXYL, "免羟基"),
    ("低羟合成", TokenType.HYDROXYL, "低羟合成"),
    ("合成低羟基", TokenType.HYDROXYL, "合成低羟基"),
    ("低羟基", TokenType.HYDROXYL, "低羟"),
    ("低羟", TokenType.HYDROXYL, "低羟"),
    ("双层合成", TokenType.PURITY_TIER, "双层合成"),
    ("合成内层", TokenType.PURITY_TIER, "合成内层"),
    ("高纯内层", TokenType.PURITY_TIER, "高纯内层"),
    ("合成标准", TokenType.PURITY_TIER, "合成标准"),
    ("东海高纯砂", TokenType.SAND_SOURCE, "东海高纯砂"),
    ("高纯天然砂", TokenType.SAND_SOURCE, "高纯天然砂"),
    ("普通天然砂", TokenType.SAND_SOURCE, "普通天然砂"),
    ("真空无泡", TokenType.BUBBLE_GRADE, "真空无泡"),
    ("电弧少泡", TokenType.BUBBLE_GRADE, "电弧少泡"),
    ("无泡", TokenType.BUBBLE_GRADE, "真空无泡"),
    ("少泡", TokenType.BUBBLE_GRADE, "电弧少泡"),
    ("B0_ULTRA_CLEAR", TokenType.BUBBLE_GRADE, "B0_ULTRA_CLEAR"),
    ("B1_LOW_BUBBLE", TokenType.BUBBLE_GRADE, "B1_LOW_BUBBLE"),
    ("B2_STANDARD", TokenType.BUBBLE_GRADE, "B2_STANDARD"),
    ("B3_REJECT_HIGH_BUBBLE", TokenType.BUBBLE_GRADE, "B3_REJECT_HIGH_BUBBLE"),
    ("N型长晶专用", TokenType.PROCESS_METHOD, "N型长晶专用"),
    ("TOPCON", TokenType.PROCESS_METHOD, "TOPCON_N_TYPE"),
    ("HJT", TokenType.PROCESS_METHOD, "HJT_HIGH_LIFE"),
    ("PERC", TokenType.PROCESS_METHOD, "PERC_STD"),
    ("电弧法", TokenType.PROCESS_METHOD, "电弧法"),
    ("石英坩埚", TokenType.MODIFIER, "石英坩埚"),
)


def restore_original_slice(raw_query: str, token: SpanToken) -> str:
    """Slice original raw_query using the token's preserved character offsets."""
    return raw_query[token.orig_start : token.orig_end]


class CrucibleQueryParserService:
    """Normalize noisy shop-floor crucible search text while keeping character-exact offsets."""

    def clean_with_offsets(
        self, raw_query: str
    ) -> tuple[str, tuple[CharSpan, ...], int, bool]:
        """Normalize width and strip invisible chars while recording exact raw [start, end) spans."""
        if not isinstance(raw_query, str):
            raise TypeError("raw_query must be a string")

        chars: list[str] = []
        spans: list[CharSpan] = []
        removed_invisible = 0
        had_fullwidth = False
        prev_space = True

        for idx, ch in enumerate(raw_query):
            if ch in _INVISIBLE_CODEPOINTS or unicodedata.category(ch) == "Cf":
                removed_invisible += 1
                continue

            if ch in _QUOTE_REPLACEMENTS:
                norm_piece = _QUOTE_REPLACEMENTS[ch]
                if ch != norm_piece:
                    had_fullwidth = True
            else:
                if unicodedata.east_asian_width(ch) in {"F", "W"} and unicodedata.normalize("NFKC", ch) != ch:
                    had_fullwidth = True
                norm_piece = unicodedata.normalize("NFKC", ch)
                if norm_piece != ch and ord(ch) >= 0xFF00:
                    had_fullwidth = True

            for piece_ch in norm_piece:
                if piece_ch.isspace() or unicodedata.category(piece_ch) == "Cc":
                    if not prev_space and chars:
                        chars.append(" ")
                        spans.append(CharSpan(idx, idx + 1))
                        prev_space = True
                    elif prev_space and spans and chars and chars[-1] == " ":
                        last_span = spans[-1]
                        spans[-1] = CharSpan(last_span.orig_start, idx + 1)
                    continue
                chars.append(piece_ch)
                spans.append(CharSpan(idx, idx + 1))
                prev_space = False

        while chars and chars[-1] == " ":
            chars.pop()
            spans.pop()

        return "".join(chars), tuple(spans), removed_invisible, had_fullwidth

    def parse(self, raw_query: str) -> ParsedCrucibleQuery:
        """Parse cleaned crucible query into typed tokens anchored to original offsets."""
        cleaned, offset_map, removed_invisible, had_fullwidth = self.clean_with_offsets(raw_query)
        if not cleaned:
            return ParsedCrucibleQuery(
                raw_query=raw_query,
                cleaned_query="",
                char_offset_map=(),
                tokens=(),
                extracted_diameter_raw=None,
                extracted_diameter_value=None,
                extracted_diameter_unit=None,
                extracted_purity_hints=(),
                extracted_bubble_hints=(),
                removed_invisible_count=removed_invisible,
                had_fullwidth=had_fullwidth,
                diameter_mentions=(),
                extracted_process_hints=(),
                status_code="EMPTY_QUERY",
                warnings=("Query is empty after stripping invisible or whitespace characters.",),
            )

        occupied = [False] * len(cleaned)
        tokens: list[SpanToken] = []

        # 1. Extract diameter specs
        for match in _DIAMETER_PATTERN.finditer(cleaned):
            start, end = match.span()
            if any(occupied[start:end]):
                continue
            for pos in range(start, end):
                occupied[pos] = True
            val = match.group("val")
            unit_raw = match.group("unit").lower()
            unit_norm = "mm" if unit_raw in {"mm", "毫米"} else "inch"
            orig_start, orig_end = self._span_bounds(offset_map, start, end)
            tokens.append(
                SpanToken(
                    raw_text=raw_query[orig_start:orig_end],
                    norm_text=f"{val}{unit_norm}",
                    token_type=TokenType.DIAMETER,
                    orig_start=orig_start,
                    orig_end=orig_end,
                    clean_start=start,
                    clean_end=end,
                    parsed_value=val,
                    unit=unit_norm,
                )
            )

        # 2. Extract explicit ppm hints
        for match in _PPM_PATTERN.finditer(cleaned):
            start, end = match.span()
            if any(occupied[start:end]):
                continue
            for pos in range(start, end):
                occupied[pos] = True
            orig_start, orig_end = self._span_bounds(offset_map, start, end)
            tokens.append(
                SpanToken(
                    raw_text=raw_query[orig_start:orig_end],
                    norm_text=f"{match.group(1)}ppm",
                    token_type=TokenType.HYDROXYL,
                    orig_start=orig_start,
                    orig_end=orig_end,
                    clean_start=start,
                    clean_end=end,
                    parsed_value=match.group(1),
                    unit="ppm",
                )
            )

        # 3. Extract domain phrases longest-first
        upper_cleaned = cleaned.upper()
        for phrase, tok_type, canonical in _DOMAIN_PHRASES:
            phrase_upper = phrase.upper()
            search_from = 0
            while True:
                idx = upper_cleaned.find(phrase_upper, search_from)
                if idx < 0:
                    break
                end = idx + len(phrase)
                search_from = end
                if any(occupied[idx:end]):
                    continue
                for pos in range(idx, end):
                    occupied[pos] = True
                orig_start, orig_end = self._span_bounds(offset_map, idx, end)
                tokens.append(
                    SpanToken(
                        raw_text=raw_query[orig_start:orig_end],
                        norm_text=canonical,
                        token_type=tok_type,
                        orig_start=orig_start,
                        orig_end=orig_end,
                        clean_start=idx,
                        clean_end=end,
                    )
                )

        # 4. Collect remaining contiguous non-space chunks as UNKNOWN/MODIFIER
        pos = 0
        n = len(cleaned)
        while pos < n:
            if occupied[pos] or cleaned[pos] == " ":
                pos += 1
                continue
            end = pos
            while end < n and not occupied[end] and cleaned[end] != " ":
                end += 1
            orig_start, orig_end = self._span_bounds(offset_map, pos, end)
            chunk = cleaned[pos:end]
            tokens.append(
                SpanToken(
                    raw_text=raw_query[orig_start:orig_end],
                    norm_text=chunk,
                    token_type=TokenType.UNKNOWN,
                    orig_start=orig_start,
                    orig_end=orig_end,
                    clean_start=pos,
                    clean_end=end,
                )
            )
            pos = end

        tokens.sort(key=lambda t: (t.clean_start, t.clean_end))

        diam_tokens = [t for t in tokens if t.token_type == TokenType.DIAMETER]
        diameter_mentions = tuple(
            DiameterMention(
                raw_text=tok.raw_text,
                value=tok.parsed_value or "",
                unit=tok.unit or "",
                orig_start=tok.orig_start,
                orig_end=tok.orig_end,
                clean_start=tok.clean_start,
                clean_end=tok.clean_end,
            )
            for tok in diam_tokens
        )
        purity_hints = tuple(
            t.norm_text
            for t in tokens
            if t.token_type in {TokenType.HYDROXYL, TokenType.PURITY_TIER, TokenType.SAND_SOURCE}
        )
        bubble_hints = tuple(
            t.norm_text for t in tokens if t.token_type == TokenType.BUBBLE_GRADE
        )
        process_hints = tuple(
            dict.fromkeys(t.norm_text for t in tokens if t.token_type == TokenType.PROCESS_METHOD)
        )

        status_code = "OK"
        warnings: list[str] = []
        if not diam_tokens and not purity_hints and not bubble_hints:
            status_code = "NO_RECOGNIZABLE_SPEC"
            warnings.append("No crucible diameter, purity, or bubble grade tokens recognized.")

        return ParsedCrucibleQuery(
            raw_query=raw_query,
            cleaned_query=cleaned,
            char_offset_map=offset_map,
            tokens=tuple(tokens),
            extracted_diameter_raw=diam_tokens[0].raw_text if diam_tokens else None,
            extracted_diameter_value=diam_tokens[0].parsed_value if diam_tokens else None,
            extracted_diameter_unit=diam_tokens[0].unit if diam_tokens else None,
            extracted_purity_hints=purity_hints,
            extracted_bubble_hints=bubble_hints,
            removed_invisible_count=removed_invisible,
            had_fullwidth=had_fullwidth,
            diameter_mentions=diameter_mentions,
            extracted_process_hints=process_hints,
            status_code=status_code,
            warnings=tuple(warnings),
        )

    @staticmethod
    def _span_bounds(offset_map: tuple[CharSpan, ...], clean_start: int, clean_end: int) -> tuple[int, int]:
        orig_start = offset_map[clean_start].orig_start
        orig_end = offset_map[clean_end - 1].orig_end
        return orig_start, orig_end
