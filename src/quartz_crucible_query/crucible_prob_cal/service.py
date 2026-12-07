"""Numerically stable shifted Softmax, Helmholtz free-energy OOD gate, and ECE calibration."""

from __future__ import annotations

import math
from decimal import Decimal, localcontext
from typing import Sequence

from quartz_crucible_query.crucible_prob_cal.contracts import (
    CalibrationFitReport,
    ProbCalibrationResult,
)
from quartz_crucible_query.wal_ledger import OutOfDistributionQueryError


def decimal_reference_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """High-precision Decimal reference oracle for shifted Softmax validation."""
    if not logits:
        return []
    if temperature <= 0.0:
        raise ValueError("temperature must be positive")
    with localcontext() as ctx:
        ctx.prec = 80
        temp_d = Decimal(str(temperature))
        scaled = [Decimal(str(x)) / temp_d for x in logits]
        max_val = max(scaled)
        exps = [(v - max_val).exp() for v in scaled]
        total = sum(exps)
        return [float(e / total) for e in exps]


class CrucibleProbCalService:
    """Calibrate candidate crucible logits and reject out-of-distribution non-crucible queries."""

    def __init__(
        self,
        default_temperature: float = 1.35,
        ood_energy_threshold: float = -1.25,
        ece_bins: int = 10,
    ) -> None:
        if default_temperature <= 0.0:
            raise ValueError("default_temperature must be positive")
        self.default_temperature = float(default_temperature)
        self.ood_energy_threshold = float(ood_energy_threshold)
        self.ece_bins = max(2, int(ece_bins))

    def shifted_logsumexp(self, logits: Sequence[float], temperature: float = 1.0) -> tuple[float, float]:
        """Compute (shifted_logsumexp, max_scaled_logit) safely for arbitrary finite logits."""
        if not logits:
            raise ValueError("logits sequence must be non-empty")
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        for val in logits:
            if not math.isfinite(val):
                raise ValueError(f"Non-finite logit encountered: {val}")
        scaled = [float(x) / temperature for x in logits]
        max_scaled = max(scaled)
        sum_exp = sum(math.exp(v - max_scaled) for v in scaled)
        lse = max_scaled + math.log(sum_exp)
        return lse, max_scaled

    def shifted_softmax(self, logits: Sequence[float], temperature: float = 1.0) -> list[float]:
        """Compute numerically stable probability distribution without exp overflow or underflow."""
        lse, _ = self.shifted_logsumexp(logits, temperature=temperature)
        return [math.exp((float(x) / temperature) - lse) for x in logits]

    def helmholtz_free_energy(self, logits: Sequence[float], temperature: float = 1.0) -> float:
        """Compute Helmholtz free energy E(z; T) = -T * LogSumExp(z / T)."""
        lse, _ = self.shifted_logsumexp(logits, temperature=temperature)
        return -temperature * lse

    def evaluate(
        self,
        logits: Sequence[float],
        temperature: float | None = None,
        ood_threshold: float | None = None,
        has_crucible_domain_tokens: bool = True,
        raise_on_ood: bool = False,
    ) -> ProbCalibrationResult:
        """Calibrate logits and run Helmholtz free-energy + domain OOD rejection."""
        temp = self.default_temperature if temperature is None else float(temperature)
        threshold = self.ood_energy_threshold if ood_threshold is None else float(ood_threshold)
        lse, _ = self.shifted_logsumexp(logits, temperature=temp)
        probs = tuple(math.exp((float(x) / temp) - lse) for x in logits)
        free_energy = -temp * lse
        best_idx = max(range(len(probs)), key=lambda idx: probs[idx])
        top_conf = probs[best_idx]

        warnings: list[str] = []
        is_ood = free_energy > threshold
        if not has_crucible_domain_tokens and free_energy > (threshold - 2.0):
            is_ood = True
            warnings.append("Missing crucible domain tokens combined with weak energy margin.")

        if is_ood:
            if raise_on_ood:
                raise OutOfDistributionQueryError(free_energy, threshold)
            return ProbCalibrationResult(
                probabilities=probs,
                predicted_index=best_idx,
                top_confidence=top_conf,
                temperature=temp,
                logsumexp_scaled=lse,
                free_energy=free_energy,
                ood_threshold=threshold,
                is_ood=True,
                decision="REJECT_OOD",
                reason_code="OOD_NON_CRUCIBLE_QUERY",
                warnings=tuple(warnings) or ("Helmholtz free energy exceeded in-distribution threshold.",),
            )

        return ProbCalibrationResult(
            probabilities=probs,
            predicted_index=best_idx,
            top_confidence=top_conf,
            temperature=temp,
            logsumexp_scaled=lse,
            free_energy=free_energy,
            ood_threshold=threshold,
            is_ood=False,
            decision="IN_DISTRIBUTION",
            reason_code="OK_CALIBRATED",
            warnings=tuple(warnings),
        )

    def compute_ece(
        self,
        confidences: Sequence[float],
        correctness: Sequence[int | bool],
        num_bins: int | None = None,
    ) -> float:
        """Compute Expected Calibration Error across equal-width confidence bins."""
        if len(confidences) != len(correctness):
            raise ValueError("confidences and correctness must have identical length")
        if not confidences:
            return 0.0
        bins = self.ece_bins if num_bins is None else max(1, int(num_bins))
        n = len(confidences)
        ece = 0.0
        for b in range(bins):
            low = b / bins
            high = (b + 1) / bins
            members = [
                (conf, 1.0 if corr else 0.0)
                for conf, corr in zip(confidences, correctness)
                if (low <= conf < high) or (b == bins - 1 and conf == 1.0)
            ]
            if not members:
                continue
            avg_conf = sum(c for c, _ in members) / len(members)
            avg_acc = sum(a for _, a in members) / len(members)
            ece += (len(members) / n) * abs(avg_acc - avg_conf)
        return ece

    def _batch_nll(self, logit_rows: Sequence[Sequence[float]], labels: Sequence[int], temperature: float) -> float:
        total = 0.0
        for row, label in zip(logit_rows, labels):
            lse, _ = self.shifted_logsumexp(row, temperature=temperature)
            log_prob = (float(row[label]) / temperature) - lse
            total -= log_prob
        return total / max(1, len(labels))

    def fit_temperature(
        self,
        logit_rows: Sequence[Sequence[float]],
        labels: Sequence[int],
    ) -> CalibrationFitReport:
        """Optimize calibration temperature via deterministic grid and golden-section search."""
        if not logit_rows or len(logit_rows) != len(labels):
            raise ValueError("logit_rows and labels must be non-empty and equal length")

        def eval_metrics(temp: float) -> tuple[float, float]:
            confs: list[float] = []
            corrs: list[int] = []
            for row, label in zip(logit_rows, labels):
                probs = self.shifted_softmax(row, temperature=temp)
                pred = max(range(len(probs)), key=lambda i: probs[i])
                confs.append(probs[pred])
                corrs.append(1 if pred == label else 0)
            return self.compute_ece(confs, corrs), self._batch_nll(logit_rows, labels, temp)

        ece_before, nll_before = eval_metrics(1.0)

        best_temp = 1.0
        best_nll = nll_before
        for step in range(1, 61):
            t_cand = 0.25 + step * 0.1
            nll = self._batch_nll(logit_rows, labels, t_cand)
            if nll < best_nll:
                best_nll = nll
                best_temp = t_cand

        left = max(0.15, best_temp - 0.15)
        right = best_temp + 0.15
        phi = (math.sqrt(5.0) - 1.0) / 2.0
        for _ in range(28):
            m1 = right - phi * (right - left)
            m2 = left + phi * (right - left)
            if self._batch_nll(logit_rows, labels, m1) < self._batch_nll(logit_rows, labels, m2):
                right = m2
            else:
                left = m1
        fitted = (left + right) / 2.0
        ece_after, nll_after = eval_metrics(fitted)
        return CalibrationFitReport(
            fitted_temperature=fitted,
            ece_before=ece_before,
            ece_after=ece_after,
            nll_before=nll_before,
            nll_after=nll_after,
            sample_count=len(labels),
        )
