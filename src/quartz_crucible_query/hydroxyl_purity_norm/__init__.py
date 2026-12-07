"""Physical normalization of 28-36 inch crucible outer diameters, hydroxyl ppm, and Al/Ca/Fe limits."""

from quartz_crucible_query.hydroxyl_purity_norm.contracts import (
    ImpurityCheckResult,
    NormalizedCrucibleSpec,
    PurityGradeSpec,
)
from quartz_crucible_query.hydroxyl_purity_norm.service import HydroxylPurityNormService

__all__ = [
    "HydroxylPurityNormService",
    "ImpurityCheckResult",
    "NormalizedCrucibleSpec",
    "PurityGradeSpec",
]
