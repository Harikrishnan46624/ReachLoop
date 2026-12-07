"""Indian telecom and data rules as constants.

Each value traces to the "Security, privacy and compliance" section of the technical design.
A campaign setting can narrow these limits but never widen them.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# TCCCPR: promotional calls only between 09:00 and 21:00 IST. The platform applies the
# same window to service campaigns as a conservative default.
LEGAL_WINDOW_START = time(9, 0)
LEGAL_WINDOW_END = time(21, 0)

# TCCCPR Third Amendment (18 Sep 2026): commercial communication is allowed for 7 days
# after a written or digital enquiry held in verifiable form.
ENQUIRY_CONTACT_PERIOD = timedelta(days=7)

# DND status is scrubbed at import and again daily; an older result is not trusted.
DND_MAX_AGE = timedelta(hours=24)

ADULT_AGE = 18


class CampaignType(StrEnum):
    PROMOTIONAL = "promotional"
    SERVICE = "service"


class CallerIdSeries(StrEnum):
    PROMOTIONAL_140 = "140"
    SERVICE_1600 = "1600"


# TRAI 140 and 1600 series (10 Jul 2026): promotional calls come from registered 140-series
# numbers; the 1600 series is for service calls by regulated entities and government.
REQUIRED_SERIES: dict[CampaignType, CallerIdSeries] = {
    CampaignType.PROMOTIONAL: CallerIdSeries.PROMOTIONAL_140,
    CampaignType.SERVICE: CallerIdSeries.SERVICE_1600,
}


class Sector(StrEnum):
    """Sectors a person can block through the DND preference registry."""

    BANKING_INSURANCE_FINANCE = "banking_insurance_finance"
    REAL_ESTATE = "real_estate"
    EDUCATION = "education"
    HEALTH = "health"
    CONSUMER_GOODS = "consumer_goods"
    COMMUNICATION_IT = "communication_it"
    TOURISM_LEISURE = "tourism_leisure"
    FOOD_BEVERAGES = "food_beverages"
    AUTOMOBILE = "automobile"
    OTHER = "other"


DND_FULL_BLOCK = "all"


def dnd_blocks(blocked_categories: Iterable[str], sector: Sector) -> bool:
    categories = set(blocked_categories)
    return DND_FULL_BLOCK in categories or sector.value in categories


class ConsentBasis(StrEnum):
    ENQUIRY = "enquiry"  # a verifiable enquiry; valid for ENQUIRY_CONTACT_PERIOD
    EXPLICIT = "explicit_consent"  # recorded consent to be called
    EXISTING_CUSTOMER = "existing_customer"  # service calls to an existing customer
