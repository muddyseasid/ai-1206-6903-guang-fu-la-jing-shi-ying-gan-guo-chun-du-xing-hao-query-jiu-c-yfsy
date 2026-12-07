"""Data contracts for temperature-scaled Softmax probability calibration and OOD rejection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ProbCalibrationResult:
    """Calibrated class probabilities and Helmholtz free-energy OOD judgment."""

    probabilities: tuple[float, ...]
    predicted_index: int
    top_confidence: float
    temperature: float
    logsumexp_scaled: float
    free_energy: float
    ood_threshold: float
    is_ood: bool
    decision: str
    reason_code: str
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize calibration result into JSON-safe dictionary."""
        return {
            "probabilities": [round(p, 8) for p in self.probabilities],
            "predicted_index": self.predicted_index,
            "top_confidence": round(self.top_confidence, 8),
            "temperature": round(self.temperature, 6),
            "logsumexp_scaled": round(self.logsumexp_scaled, 6),
            "free_energy": round(self.free_energy, 6),
            "ood_threshold": round(self.ood_threshold, 6),
            "is_ood": self.is_ood,
            "decision": self.decision,
            "reason_code": self.reason_code,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class CalibrationFitReport:
    """Summary of validation temperature optimization and before/after ECE reduction."""

    fitted_temperature: float
    ece_before: float
    ece_after: float
    nll_before: float
    nll_after: float
    sample_count: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize calibration fit diagnostics."""
        return {
            "fitted_temperature": round(self.fitted_temperature, 6),
            "ece_before": round(self.ece_before, 6),
            "ece_after": round(self.ece_after, 6),
            "nll_before": round(self.nll_before, 6),
            "nll_after": round(self.nll_after, 6),
            "sample_count": self.sample_count,
        }
