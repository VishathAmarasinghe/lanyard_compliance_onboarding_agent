"""Image quality from the scan worker's hints (SPEC-07 R07-4): blur, brightness and size.

The blur score is the variance of the Laplacian on a grey copy at most 1024 px wide, so a lower
score is a blurrier image. The assessment gives a confidence cap that falls smoothly as the
image gets worse, so the same photo taken blurrier always ends with lower confidence (R11-7).
"""

from __future__ import annotations

from dataclasses import dataclass

from lanyard_contracts.documents import CheckOutcome, CheckResult
from lanyard_contracts.events import ImageQuality

from lanyard_checks.results import result

BLUR_POOR = 25.0
BLUR_GOOD = 100.0
DARK_POOR, DARK_FAIR = 40.0, 70.0
BRIGHT_FAIR, BRIGHT_POOR = 215.0, 240.0
SIDE_POOR, SIDE_FAIR = 500, 900

CAP_FLOOR = 0.35  # the cap for the worst image Lanyard still tries to read


@dataclass(frozen=True)
class ImageAssessment:
    """How good an image is, and the most confidence a value read from it can have."""

    outcome: CheckOutcome  # pass = good, inconclusive = fair, fail = poor
    cap: float
    reasons: tuple[str, ...]


def _scale(value: float, low: float, high: float) -> float:
    """0 at or below `low`, 1 at or above `high`, linear between."""
    if value <= low:
        return 0.0
    if value >= high:
        return 1.0
    return (value - low) / (high - low)


def assess(quality: ImageQuality) -> ImageAssessment:
    reasons: list[str] = []
    blur = _scale(quality.blur_score, BLUR_POOR, BLUR_GOOD)
    if quality.blur_score < BLUR_POOR:
        reasons.append(f"very blurred (score {quality.blur_score:.0f})")
    elif quality.blur_score < BLUR_GOOD:
        reasons.append(f"somewhat blurred (score {quality.blur_score:.0f})")

    brightness = quality.mean_brightness
    if brightness < DARK_FAIR:
        light = _scale(brightness, DARK_POOR, DARK_FAIR)
        reasons.append("too dark" if brightness < DARK_POOR else "dark")
    elif brightness > BRIGHT_FAIR:
        light = 1.0 - _scale(brightness, BRIGHT_FAIR, BRIGHT_POOR)
        reasons.append("overexposed or glare" if brightness > BRIGHT_POOR else "very bright")
    else:
        light = 1.0

    side = min(quality.width_px, quality.height_px)
    size = _scale(side, SIDE_POOR, SIDE_FAIR)
    if side < SIDE_FAIR:
        reasons.append(f"low resolution ({quality.width_px}x{quality.height_px})")

    worst = min(blur, light, size)
    cap = round(CAP_FLOOR + (1.0 - CAP_FLOOR) * worst, 4)
    poor = (
        quality.blur_score < BLUR_POOR
        or not DARK_POOR <= brightness <= BRIGHT_POOR
        or side < SIDE_POOR
    )
    if poor:
        outcome = CheckOutcome.FAIL
    elif reasons:
        outcome = CheckOutcome.INCONCLUSIVE
    else:
        outcome = CheckOutcome.PASS
    return ImageAssessment(outcome=outcome, cap=cap, reasons=tuple(reasons))


def check_image_quality(quality: ImageQuality, *, subject: str) -> CheckResult:
    """`image_quality`: pass for a good image, inconclusive for a fair one, fail for a poor one."""
    assessment = assess(quality)
    detail = (
        "Image quality is good."
        if not assessment.reasons
        else "Image is " + ", ".join(assessment.reasons) + "."
    )
    return result("image_quality", subject, assessment.outcome, detail)
