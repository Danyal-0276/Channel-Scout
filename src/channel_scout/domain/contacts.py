"""Recognize public business addresses and normalize recipients for exact comparisons."""

import re

BUSINESS_EMAIL = re.compile(
    r"(?<![\w.+-])[A-Z0-9][A-Z0-9_.+-]{0,63}@[A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?"
    r"(?:\.[A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?)*\.[A-Z]{2,24}(?![\w-])",
    re.I | re.ASCII,
)


BUSINESS_CONTEXT = re.compile(
    r"\b(business|contact|inquiries|enquiries|sponsor\w*|collab\w*|partnership\w*)\b",
    re.I,
)


URL = re.compile(r"https?://[^\s<>\x22]+", re.I)


def normalize_email(value: str) -> str:
    normalized = value.strip().lower()
    if (
        len(normalized) > 254
        or not BUSINESS_EMAIL.fullmatch(normalized)
        or ".." in normalized
    ):
        raise ValueError("invalid email address")
    return normalized


def business_emails(content: str, trusted_contact_page: bool = False) -> set[str]:
    result = set()
    for match in BUSINESS_EMAIL.finditer(content):
        context = content[max(0, match.start() - 100) : match.end() + 50]
        if trusted_contact_page or BUSINESS_CONTEXT.search(context):
            try:
                result.add(normalize_email(match.group()))
            except ValueError:
                pass
    return result
