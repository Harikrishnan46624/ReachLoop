"""A/B tests of a campaign's opening line or offer: who gets which variant, and is the gap real?"""

from __future__ import annotations

import hashlib
import math
import uuid
from dataclasses import dataclass

from reachloop.domain.campaigns.spec import Experiment

# Below this many reached contacts in a variant, no winner is called.
MIN_REACHED = 30


def variant_for(experiment: Experiment, campaign_id: uuid.UUID, contact_id: uuid.UUID) -> str:
    """The variant a contact hears in a campaign: stable, and spread by the variants' weights."""
    total = sum(v.weight for v in experiment.variants)
    digest = hashlib.sha256(f"{campaign_id}:{contact_id}".encode()).digest()
    point = int.from_bytes(digest[:8], "big") % total
    for variant in experiment.variants:
        if point < variant.weight:
            return variant.key
        point -= variant.weight
    return experiment.variants[-1].key


@dataclass(frozen=True)
class Comparison:
    """Booking rates of the best variant and the runner-up, and whether the gap is likely real."""

    leader: str | None
    p_value: float | None
    significant: bool
    enough_data: bool


def compare(results: dict[str, tuple[int, int]]) -> Comparison:
    """results: variant key -> (successes, reached). A two-sided two-proportion z-test of the
    leader against the runner-up, significant at p < 0.05 once each has MIN_REACHED reached."""
    ranked = sorted(
        ((key, s, n) for key, (s, n) in results.items() if n > 0), key=lambda r: r[1] / r[2], reverse=True
    )
    if len(ranked) < 2:
        return Comparison(None, None, False, False)
    (k1, s1, n1), (_, s2, n2) = ranked[0], ranked[1]
    enough = n1 >= MIN_REACHED and n2 >= MIN_REACHED
    pooled = (s1 + s2) / (n1 + n2)
    spread = math.sqrt(pooled * (1 - pooled) * (1 / n1 + 1 / n2))
    if spread == 0:
        return Comparison(k1 if s1 / n1 > s2 / n2 else None, None, False, enough)
    z = (s1 / n1 - s2 / n2) / spread
    p = math.erfc(abs(z) / math.sqrt(2))
    return Comparison(k1, round(p, 4), enough and p < 0.05, enough)
