"""Build geographic search terms and evaluate public evidence for a requested location."""

import re

import pycountry

from .values import place_text


def search_topic(query: str, criteria: dict) -> str:
    country = pycountry.countries.get(alpha_2=criteria.get("country", ""))
    parts = [query]
    for place in (criteria.get("city", ""), country.name if country else ""):
        if place and not re.search(
            rf"(?<!\w){re.escape(place_text(place))}(?!\w)", place_text(" ".join(parts))
        ):
            parts.append(place)
    return " ".join(parts)


def location_result(country: str, description: str, criteria: dict) -> tuple[str, str]:
    target, city = criteria.get("country"), criteria.get("city")
    if not target and not city:
        return "Any location", ""
    if target and country and country != target:
        return "Outside target", "country_mismatch"
    if target and country == target and not city:
        return "Country matches", "channel_country_matches"
    explicit = re.compile(
        r"^(?:(?:we are|we're|i am|i'm|our (?:team|channel|studio) is)\s+)?"
        r"(?:based|located|headquartered)\s+in\s+(.+)$"
    )
    claims = []
    for sentence in re.split(r"[.!?;\n|—]+", description):
        wording = place_text(sentence)
        match = explicit.match(wording)
        if match and not re.search(r"\b(?:until|formerly|previously)\b", wording):
            claims.append(match.group(1))
    if target and not country:
        name = re.escape(place_text(pycountry.countries.get(alpha_2=target).name))
        if not city:
            if any(re.search(rf"(?:^|,\s*){name}$", value) for value in claims):
                return "Country stated", "explicit_country_statement"
            return "Unverified", "country_not_confirmed"
        place = re.escape(place_text(city))
        combined = rf"{place}(?:\s+|,\s*|,\s*[^,]{{1,50}},\s*){name}"
        if any(re.fullmatch(combined, value) for value in claims):
            return "City stated", "explicit_city_country_statement"
        return "Unverified", "country_not_confirmed"
    if city and any(
        re.match(rf"{re.escape(place_text(city))}(?!\w)", value) for value in claims
    ):
        return "City stated", "explicit_city_statement"
    return "Unverified", "city_not_confirmed"
