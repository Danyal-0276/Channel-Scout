"""Import explicitly pasted leads from the operator's existing Leads tab."""

import re
import time
from urllib.parse import parse_qs, unquote, urlsplit

from .domain import CHANNEL_ID, business_emails, fingerprint, normalize_email, text
from .integrations import ApiError
from .pitches import video_packet


SOURCE_LABEL = "Added by Abdullah"
REGISTERED = "Registered — see Leads after sync"
INTAKE_HEADER_ROW = 1004
INTAKE_FIRST_ROW = 1005
INTAKE_END_ROW = 2000
INTAKE_HEADERS = ["Channel name", "Outreach email", "Niche (optional)", "YouTube link or @handle", "Import status"]
INTAKE_INPUTS = "CV"
INTAKE_STATUS = "CZ"
INTAKE_KEY = "DA"
PUBLISHED_SOURCE = "CU"
_VIDEO_ID = re.compile(r"[\w-]{11}\Z", flags=re.ASCII)
_HANDLE = re.compile(r"@[\w.·-]{1,40}\Z")
_CHANNEL_PARTS = "snippet,statistics,contentDetails,topicDetails"


def intake_ready(sheets):
    try:
        return sheets.rows(
            f"'Leads'!{INTAKE_INPUTS}{INTAKE_HEADER_ROW}:{INTAKE_STATUS}{INTAKE_HEADER_ROW}"
        ) == [INTAKE_HEADERS]
    except ApiError as error:
        if error.code != "http_400":
            raise
        return False


def channel_locator(value):
    if CHANNEL_ID.fullmatch(value):
        return "id", value
    if _HANDLE.fullmatch(value):
        return "forHandle", value
    url = urlsplit(value if "://" in value else f"https://{value}")
    if url.scheme not in {"https", "http"} or url.username or url.password:
        raise ValueError("Use a YouTube URL, channel ID, or @handle")
    parts = unquote(url.path).strip("/").split("/")
    if url.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if CHANNEL_ID.fullmatch(parts[-1]) and parts[0] == "channel" and len(parts) == 2:
            return "id", parts[-1]
        if _HANDLE.fullmatch(parts[0]):
            return "forHandle", parts[0]
        if parts[0] == "user" and len(parts) == 2 and parts[1]:
            return "forUsername", parts[1]
        if parts[0] in {"shorts", "live"} and len(parts) == 2:
            video = parts[1]
        else:
            video = parse_qs(url.query).get("v", [""])[0] if parts[0] == "watch" else ""
    elif url.hostname == "youtu.be" and len(parts) == 1:
        video = parts[0]
    else:
        video = ""
    if _VIDEO_ID.fullmatch(video):
        return "video", video
    raise ValueError("Use a YouTube URL, channel ID, or @handle")


def resolve_channel(youtube, name, locator, email, niche):
    if locator:
        kind, value = channel_locator(locator)
        if kind == "video":
            video = youtube.public_video_descriptions([value]).get(value, {})
            kind, value = "id", video.get("channelId", "")
            if not CHANNEL_ID.fullmatch(value):
                raise ValueError("Video unavailable — paste the channel link")
        items = youtube.get("channels", part=_CHANNEL_PARTS, **{kind: value}).get("items", [])
    else:
        matches = youtube.get("search", part="snippet", type="channel", q=name, maxResults=5).get("items", [])
        ids = sorted({item.get("id", {}).get("channelId", "") for item in matches} - {""})
        candidates = youtube.get("channels", part=_CHANNEL_PARTS, id=",".join(ids)).get("items", []) if ids else []
        niche_pattern = re.compile(r"\b" + re.escape(text(niche, 100)) + r"\b", re.I) if niche else None
        items = [
            item for item in candidates
            if text(item.get("snippet", {}).get("title"), 150).casefold() == name.casefold()
        ]
        if len(items) == 1:
            description = items[0].get("snippet", {}).get("description") or ""
            if email not in business_emails(description) and not (niche_pattern and niche_pattern.search(description)):
                items = []
    if len(items) != 1 or not CHANNEL_ID.fullmatch(items[0].get("id", "")):
        raise ValueError("Paste the channel link or @handle to confirm the match")
    return items[0]


def channel_metadata(youtube, channel):
    snippet = channel.get("snippet", {})
    stats = channel.get("statistics", {})
    playlist = channel.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
    dates, titles, ids = [], [], []
    if playlist:
        dates, _, titles, ids = youtube.uploads(playlist, page_limit=2)
    videos = video_packet(ids, youtube.public_video_descriptions(ids), channel["id"]) if ids else []
    subscribers = stats.get("subscriberCount", "")
    return {
        "title": text(snippet.get("title"), 150),
        "description": text(snippet.get("description"), 4000),
        "country": snippet.get("country", ""),
        "subscribers": int(subscribers) if str(subscribers).isdigit() and not stats.get("hiddenSubscriberCount") else None,
        "publications": sorted(dates, reverse=True)[:50],
        "recent_upload_titles": titles,
        "recent_videos": videos,
        "content_format": "Unknown",
        "upload_format": "Unknown",
    }


def import_one(db, youtube, values, key, verify_input):
    name, address, niche, locator = values
    if any(value.startswith("=") for value in values):
        raise ValueError("Paste values only")
    try:
        email = normalize_email(address)
    except ValueError:
        raise ValueError("Enter one valid outreach email") from None
    if not (name or locator):
        raise ValueError("Enter a channel name, link, or @handle")
    if db.execute("SELECT 1 FROM channels WHERE manual_intake_key=%s", (key,)).fetchone():
        return REGISTERED
    channel = resolve_channel(youtube, text(name, 150), locator, email, niche)
    channel_id = channel["id"]
    if db.execute("SELECT 1 FROM channels WHERE id=%s", (channel_id,)).fetchone():
        return "Already in Leads or archived — use the existing record"
    metadata = channel_metadata(youtube, channel)
    topics = channel.get("topicDetails", {}).get("topicCategories", [])
    public_topics = [unquote(urlsplit(topic).path.rsplit("/", 1)[-1]).replace("_", " ") for topic in topics]
    niche = text(niche or (public_topics[-1] if public_topics else ""), 100)
    if not verify_input():
        return None
    if db.register_manual_lead(channel_id, metadata, email, niche, key):
        return REGISTERED
    return "Already recorded or address on hold — check the existing record"


def import_pasted_leads(db, sheets, youtube, report, *, deadline=None, limit=10):
    if not intake_ready(sheets):
        return
    report["paste_area_checked"] = True
    start = INTAKE_FIRST_ROW
    rows = sheets.rows(f"'Leads'!{INTAKE_INPUTS}{start}:{INTAKE_KEY}{INTAKE_END_ROW}",
                      params={"valueRenderOption": "FORMULA"})
    handled = 0
    for number, row in enumerate(rows, start):
        values = [str(value).strip() for value in (row + [""] * 4)[:4]]
        if not any(values):
            continue
        key = fingerprint("manual-lead-v1", values)
        if len(row) >= 6 and row[5] == key:
            continue
        if handled >= limit or (deadline is not None and time.monotonic() >= deadline):
            break
        handled += 1
        address = f"'Leads'!{INTAKE_INPUTS}{number}:CY{number}"

        def still_current():
            current = sheets.rows(address, params={"valueRenderOption": "FORMULA"})
            return bool(current and [str(value).strip() for value in (current[0]+[""]*4)[:4]] == values)

        try:
            status = import_one(db, youtube, values, key, still_current)
            metric = "pasted_leads_registered" if status == REGISTERED else "pasted_leads_already_recorded"
            receipt = key
        except ValueError as error:
            status, metric, receipt = str(error), "pasted_leads_need_input", key
        except ApiError as error:
            if error.service != "youtube":
                raise
            if error.status in {400, 404}:
                status, metric, receipt = "Check the YouTube link or @handle", "pasted_leads_need_input", key
            else:
                status, metric, receipt = "YouTube unavailable — will retry", "pasted_leads_deferred", ""
        if status is not None and still_current():
            sheets.put(f"'Leads'!{INTAKE_STATUS}{number}:{INTAKE_KEY}{number}", [[status, receipt]])
            report[metric] = report.get(metric, 0) + 1
