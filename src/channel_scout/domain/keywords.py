"""Parse keyword rows into normalized discovery criteria shared by search and matching."""

import re

import pycountry

from .values import fingerprint, text

DEFAULT_EXCLUSIONS = ("BD", "IN", "PK")
COUNTRY_ALIASES = {
    "uk": "GB",
    "uae": "AE",
    "usa": "US",
    "south korea": "KR",
    "north korea": "KP",
}


def country_code(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if value.casefold() in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[value.casefold()]
    try:
        return pycountry.countries.lookup(value).alpha_2
    except LookupError:
        raise ValueError("unrecognized country") from None


def target_countries(value: str) -> list[str]:
    try:
        return [country_code(value)]
    except ValueError:
        if not re.search(r"[,\r\n]", value):
            raise
    entries = [entry for entry in re.split(r"[,\r\n]+", value) if entry.strip()]
    if not entries:
        raise ValueError("unrecognized country")
    return list(dict.fromkeys(country_code(entry) for entry in entries))


def subscriber_bound(value, default):
    if value is None or str(value).strip() == "":
        return default
    if isinstance(value, bool):
        raise ValueError("subscriber bound must be a whole number")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    number = str(value).strip().replace(",", "")
    if not re.fullmatch(r"[0-9]{1,12}", number):
        raise ValueError("subscriber bound must be a nonnegative whole number")
    return int(number)


def read_criteria(row: dict) -> dict:
    country = country_code(str(row.get("country") or ""))
    city = text(row.get("city / town"), 100)
    mode = str(row.get("location policy") or "review uncertain").strip().lower()
    if mode not in {"review uncertain", "confirmed only"}:
        raise ValueError("invalid location policy")
    low = subscriber_bound(row.get("min subscribers"), 1_000)
    high = subscriber_bound(row.get("max subscribers"), 1_000_000)
    if low > high:
        raise ValueError("minimum exceeds maximum")
    raw = str(row.get("excluded countries") or "").strip()
    if not raw:
        excluded = sorted(set(DEFAULT_EXCLUSIONS) - {country})
    elif raw.casefold() == "none":
        excluded = []
    else:
        excluded = sorted(
            {country_code(entry) for entry in raw.split(",") if entry.strip()}
        )
        if not excluded or country in excluded:
            raise ValueError("invalid or contradictory country exclusions")
    options = {}
    for name, value, default in (
        ("country", country, ""),
        ("city", city, ""),
        ("location_policy", mode, "review uncertain"),
        ("min_subscribers", low, 1_000),
        ("max_subscribers", high, 1_000_000),
        ("excluded_countries", excluded, list(DEFAULT_EXCLUSIONS)),
    ):
        if value != default:
            options[name] = value
    return options


def parse_keywords(rows: list[list]) -> tuple[list[dict], int]:
    names = [str(field).strip().lower() for field in rows[0]] if rows else []
    if len(set(names)) != len(names) or not {"niche", "keyword", "enabled"} <= set(
        names
    ):
        raise ValueError("missing or duplicate Keywords headers")
    records = {}
    invalid = 0
    for values in rows[1:]:
        if not any(values):
            continue
        row = dict(zip(names, values))
        enabled = str(row.get("enabled", "")).strip().lower()
        if enabled in {"", "false", "no", "0"}:
            continue
        niche = text(row.get("niche"), 100)
        queries = [
            text(phrase, 200)
            for phrase in re.split(r"[,\r\n]+", str(row.get("keyword") or ""))
            if phrase.strip()
        ]
        mode = str(row.get("search mode") or "channel").strip().lower()
        mode = {"channel search": "channel", "video search": "video"}.get(mode, mode)
        if (
            enabled not in {"true", "yes", "1"}
            or not niche
            or not queries
            or mode not in {"channel", "video"}
        ):
            invalid += 1
            continue
        try:
            countries = target_countries(str(row.get("country") or ""))
            criteria_by_country = [
                read_criteria({**row, "country": country}) for country in countries
            ]
        except ValueError:
            invalid += 1
            continue
        target = text(row.get("target format"), 60)
        for query in queries:
            identity = (niche.casefold(), query.casefold(), mode)
            for criteria in criteria_by_country:
                key = (
                    fingerprint(*identity, criteria)
                    if criteria
                    else fingerprint(*identity)
                )
                records[key] = dict(
                    id=key,
                    niche=niche,
                    query=query,
                    mode=mode,
                    target_format=target,
                    criteria=criteria,
                )
    return list(records.values()), invalid
