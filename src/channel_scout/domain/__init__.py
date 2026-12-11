"""Public entry points for ChannelScout's provider-independent data and rules."""

from .contacts import BUSINESS_CONTEXT, BUSINESS_EMAIL, URL, business_emails, normalize_email
from .drafts import DraftOutput, validate_draft
from .keywords import (
    COUNTRY_ALIASES, DEFAULT_EXCLUSIONS, country_code, parse_keywords,
    read_criteria, subscriber_bound,
)
from .location import location_result, search_topic
from .selection import classify, classify_activity, lead_priority
from .values import (
    CHANNEL_ID, OUTREACH_START_HOUR, OUTREACH_TIMEZONE, OUTREACH_WINDOW_LABEL,
    as_time, fingerprint, place_text, text,
)
