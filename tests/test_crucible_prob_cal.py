"""Unit tests for crucible_prob_cal shifted Softmax stability and Helmholtz OOD rejection."""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quartz_crucible_query.crucible_prob_cal import (
    CrucibleProbCalService,
    decimal_reference_softmax,
)
from quartz_crucible_query.wal_ledger import OutOfDistributionQueryError


class TestCrucibleProbCal(unittest.TestCase):
    def setUp(self) -> None:
        self.cal = CrucibleProbCalService(default_temperature=1.35, ood_energy_threshold=-1.25)

    def test_extreme_logits_plus_minus_500_match_decimal_oracle(self) -> None:
        extreme_logits = [500.0, 498.5, -500.0, -495.0]
        probs = self.cal.shifted_softmax(extreme_logits, temperature=1.35)
        oracle = decimal_reference_softmax(extreme_logits, temperature=1.35)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=12)
        for p, ref in zip(probs, oracle):
            self.assertLess(abs(p - ref), 1e-12)

    def test_all_negative_extreme_logits_do_not_underflow_to_zero_sum(self) -> None:
        neg_logits = [-500.0, -502.0, -510.0, -600.0]
        probs = self.cal.shifted_softmax(neg_logits, temperature=1.0)
        oracle = decimal_reference_softmax(neg_logits, temperature=1.0)
        self.assertAlmostEqual(sum(probs), 1.0, places=12)
        for p, ref in zip(probs, oracle):
            self.assertLess(abs(p - ref), 1e-12)

    def test_naive_exp_overflows_while_shifted_softmax_succeeds(self) -> None:
        with self.assertRaises(OverflowError):
            _ = [math.exp(x) for x in [800.0, 799.0, -800.0]]
        res = self.cal.evaluate([800.0, 799.0, -800.0], has_crucible_domain_tokens=True)
        self.assertFalse(res.is_ood)
        self.assertAlmostEqual(sum(res.probabilities), 1.0, places=12)

    def test_helmholtz_free_energy_rejects_ood_non_crucible_query(self) -> None:
        ood_logits = [-4.2, -4.5, -4.8, -5.1]
        res = self.cal.evaluate(ood_logits, has_crucible_domain_tokens=False)
        self.assertTrue(res.is_ood)
        self.assertEqual(res.decision, "REJECT_OOD")
        self.assertEqual(res.reason_code, "OOD_NON_CRUCIBLE_QUERY")
        self.assertGreater(res.free_energy, res.ood_threshold)

        with self.assertRaises(OutOfDistributionQueryError):
            self.cal.evaluate(ood_logits, has_crucible_domain_tokens=False, raise_on_ood=True)

    def test_temperature_fitting_reduces_ece_on_overconfident_logits(self) -> None:
        logit_rows = [
            [4.8, 0.2, -1.0],
            [4.5, 0.4, -0.5],
            [0.3, 4.2, -1.0],
            [4.6, 0.5, -1.2],
            [-0.4, 4.4, 0.2],
            [4.1, 0.8, -0.3],
            [0.2, 0.5, 4.3],
            [4.9, 0.1, -0.8],
        ]
        # Overconfident logits with noisy labels so T>1 reduces ECE and NLL
        labels = [0, 1, 1, 0, 0, 0, 2, 0]
        fit = self.cal.fit_temperature(logit_rows, labels)
        self.assertGreater(fit.fitted_temperature, 1.0)
        self.assertLessEqual(fit.nll_after, fit.nll_before)
        self.assertLessEqual(fit.ece_after, fit.ece_before)

    def test_non_finite_logits_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.cal.shifted_softmax([1.0, float("nan"), 0.0])


if __name__ == "__main__":
    unittest.main()
