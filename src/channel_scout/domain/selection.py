"""Apply lead eligibility, upload activity, and workbook priority rules."""

from datetime import datetime, timedelta

from .keywords import DEFAULT_EXCLUSIONS
from .values import as_time


def lead_priority(selection: str, contact: str, draft: str) -> str:
    if selection == "Excluded":
        return "Excluded"
    if contact == "Verified public contact":
        return "High"
    if selection == "Needs Review":
        return "Review"
    if contact == "Manual contact" and draft == "Pending Approval":
        return "High"
    return "Standard"


def classify(
    subscribers,
    hidden: bool,
    country: str,
    activity: str,
    activity_enabled: bool,
    criteria=None,
) -> tuple[str, str]:
    criteria = criteria or {}
    if country.upper() in criteria.get("excluded_countries", DEFAULT_EXCLUSIONS):
        return "Excluded", "excluded_country"
    if hidden or subscribers is None:
        return "Needs Review", "subscriber_count_unknown"
    if (
        not criteria.get("min_subscribers", 1_000)
        <= subscribers
        <= criteria.get("max_subscribers", 1_000_000)
    ):
        return "Excluded", "subscriber_count_out_of_range"
    if activity_enabled and activity == "Inactive":
        return "Excluded", "no_recent_uploads"
    if activity_enabled and activity == "Unknown":
        return "Needs Review", "upload_history_incomplete"
    return "Qualified", "passed_filters"


def classify_activity(publications: list[str], complete: bool, now: datetime) -> str:
    cutoff = now - timedelta(days=90)
    count = sum(cutoff <= as_time(value) <= now for value in publications)
    if count >= 4:
        return "Active"
    if not complete:
        return "Unknown"
    return "Slow Uploads" if count else "Inactive"
