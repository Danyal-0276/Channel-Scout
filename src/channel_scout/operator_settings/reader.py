"""Interpret workbook controls and construct the sender profile for the drafting job."""

from ..config import ConfigError
from ..domain import BUSINESS_EMAIL, URL, text


def find_tab(sheets, title):
    return next(
        (
            tab["properties"]
            for tab in sheets.metadata().get("sheets", [])
            if tab["properties"]["title"] == title
        ),
        None,
    )


def read_settings(sheets):
    if not find_tab(sheets, "Settings"):
        return {}
    rows = sheets.rows("'Settings'!A4:B10", params={"valueRenderOption": "FORMULA"})
    names = {
        "Sender name",
        "Video editing offer",
        "Call to action",
        "Prepare outreach drafts",
        "Run discovery",
    }
    values = {}
    for row in rows:
        if not row or row[0] not in names:
            continue
        name = row[0]
        value = str(row[1]).strip() if len(row) > 1 else ""
        if name in values or value.startswith("="):
            raise ConfigError(f"Invalid Settings value for {name}")
        if name in {"Prepare outreach drafts", "Run discovery"} and value not in {
            "Yes",
            "No",
        }:
            raise ConfigError(f"Choose Yes or No for {name} in Settings")
        values[name] = value
    if values.keys() != names:
        raise ConfigError("Settings is missing a required row")
    return values


def draft_profile(values, settings):
    if not values:
        return settings.require("CHANNELSCOUT_OFFER"), ""
    sender = text(values["Sender name"], 80)
    offer = text(values["Video editing offer"], 500)
    call = text(values["Call to action"], 200)
    if not sender or not offer or BUSINESS_EMAIL.search(sender) or URL.search(sender):
        raise ConfigError("Enter a sender name and video editing offer in Settings")
    return offer + (f" Call to action: {call}" if call else ""), sender
