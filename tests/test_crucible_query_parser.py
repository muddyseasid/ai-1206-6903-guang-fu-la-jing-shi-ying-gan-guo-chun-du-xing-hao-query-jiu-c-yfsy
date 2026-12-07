"""Unit tests for crucible_query_parser cleaning, tokenization, and offset alignment."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quartz_crucible_query.crucible_query_parser import (
    CrucibleQueryParserService,
    TokenType,
    restore_original_slice,
)


class TestCrucibleQueryParser(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = CrucibleQueryParserService()

    def test_exact_offset_restoration_with_bom_fullwidth_and_zwsp(self) -> None:
        raw = "\ufeff３２″\u200b　高纯内层\u00a0低羟\u200d电弧少泡"
        parsed = self.parser.parse(raw)
        self.assertTrue(parsed.had_fullwidth)
        self.assertEqual(parsed.removed_invisible_count, 3)
        self.assertNotIn("\u00a0", parsed.cleaned_query)
        self.assertEqual(parsed.extracted_diameter_value, "32")
        self.assertEqual(parsed.extracted_diameter_unit, "inch")
        for token in parsed.tokens:
            self.assertEqual(restore_original_slice(raw, token), token.raw_text)
        diam_tok = next(t for t in parsed.tokens if t.token_type == TokenType.DIAMETER)
        self.assertEqual(diam_tok.raw_text, "３２″")
        self.assertEqual(raw[diam_tok.orig_start : diam_tok.orig_end], "３２″")

    def test_combining_diacritic_and_emoji_offset_alignment(self) -> None:
        raw = "🔥 e\u0301 34英寸\u200b 双层合成 真空无泡"
        parsed = self.parser.parse(raw)
        diam_tok = next(t for t in parsed.tokens if t.token_type == TokenType.DIAMETER)
        self.assertEqual(raw[diam_tok.orig_start : diam_tok.orig_end], "34英寸")
        synth_tok = next(t for t in parsed.tokens if t.norm_text == "双层合成")
        self.assertEqual(raw[synth_tok.orig_start : synth_tok.orig_end], "双层合成")
        bubble_tok = next(t for t in parsed.tokens if t.norm_text == "真空无泡")
        self.assertEqual(raw[bubble_tok.orig_start : bubble_tok.orig_end], "真空无泡")

    def test_millimeter_and_ppm_token_extraction(self) -> None:
        raw = "813mm <=5ppm 免羟基 石英坩埚"
        parsed = self.parser.parse(raw)
        self.assertEqual(parsed.extracted_diameter_value, "813")
        self.assertEqual(parsed.extracted_diameter_unit, "mm")
        ppm_tok = next(t for t in parsed.tokens if t.unit == "ppm")
        self.assertEqual(ppm_tok.parsed_value, "5")
        self.assertEqual(raw[ppm_tok.orig_start : ppm_tok.orig_end], "<=5ppm")

    def test_empty_and_invisible_only_queries(self) -> None:
        for raw in ("", "   \t\n  ", "\ufeff\u200b\u200d\u00a0"):
            parsed = self.parser.parse(raw)
            self.assertEqual(parsed.status_code, "EMPTY_QUERY")
            self.assertEqual(parsed.cleaned_query, "")
            self.assertEqual(parsed.tokens, ())

    def test_unrecognized_non_crucible_query_flag(self) -> None:
        raw = "碳碳复合材料导流筒 石墨保温毡"
        parsed = self.parser.parse(raw)
        self.assertEqual(parsed.status_code, "NO_RECOGNIZABLE_SPEC")
        self.assertEqual(parsed.extracted_purity_hints, ())
        self.assertEqual(parsed.extracted_bubble_hints, ())

    def test_idempotent_reparse_on_cleaned_output(self) -> None:
        raw = "３６″\u200b N型长晶专用 免羟基 东海高纯砂"
        first = self.parser.parse(raw)
        second = self.parser.parse(first.cleaned_query)
        self.assertEqual(first.cleaned_query, second.cleaned_query)
        self.assertEqual(
            [t.norm_text for t in first.tokens],
            [t.norm_text for t in second.tokens],
        )


    def test_all_diameter_mentions_are_retained_with_offsets(self) -> None:
        raw = '32" 合成内层 813mm'
        parsed = self.parser.parse(raw)
        self.assertEqual(len(parsed.diameter_mentions), 2)
        inch_mention, mm_mention = parsed.diameter_mentions
        self.assertEqual(inch_mention.unit, "inch")
        self.assertEqual(inch_mention.value, "32")
        self.assertEqual(raw[inch_mention.orig_start:inch_mention.orig_end], '32"')
        self.assertEqual(mm_mention.unit, "mm")
        self.assertEqual(mm_mention.value, "813")
        self.assertEqual(raw[mm_mention.orig_start:mm_mention.orig_end], "813mm")
        # Legacy first-diameter fields remain backward compatible.
        self.assertEqual(parsed.extracted_diameter_value, "32")
        self.assertEqual(parsed.extracted_diameter_unit, "inch")

    def test_process_method_hints_are_collected_separately(self) -> None:
        parsed = self.parser.parse("32英寸 TOPCON 合成内层")
        self.assertIn("TOPCON_N_TYPE", parsed.extracted_process_hints)
        self.assertNotIn("TOPCON_N_TYPE", parsed.extracted_purity_hints)


if __name__ == "__main__":
    unittest.main()
