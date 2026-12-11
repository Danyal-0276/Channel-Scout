"""Import explicitly pasted leads from the operator's existing Leads tab."""

import re
import time
from urllib.parse import parse_qs, unquote, urlsplit

from .domain import CHANNEL_ID, business_emails, fingerprint, normalize_email, text
from .integrations import ApiError
from .pitches import video_packet


SOURCE_LABEL = "Added by Abdullah"
REGISTERED = "Registered — see Leads after sync"
INLINE_KEY_PREFIX = "inline:"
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
INLINE_INPUT_HEADER = ["Lead action", "Niche", "Channel Name", "Channel URL", "Channel ID",
                       "Subscribers", "Country", "Email Source URL", "Last Upload Date",
                       "Upload Status", "Outreach email"]


def intake_ready(sheets):
    try:
        return sheets.rows(
            f"'Leads'!{INTAKE_INPUTS}{INTAKE_HEADER_ROW}:{INTAKE_STATUS}{INTAKE_HEADER_ROW}"
        ) == [INTAKE_HEADERS]
    except ApiError as error:
        if error.code != "http_400":
            raise
        return False


def table_intake_ready(sheets):
    return sheets.rows("'Leads'!AA4:AK4") == [INLINE_INPUT_HEADER]


def table_input(row):
    cells = (row + [""] * 11)[:11]
    if cells[4]:
        return []
    values = [str(cells[column]).strip() for column in (2, 10, 1, 3)]
    if not any(values) or any(value.startswith("=") for value in values):
        return []
    return values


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
    inline = key.startswith(INLINE_KEY_PREFIX)
    existing = db.execute(
        "SELECT sheet_synced, archive_reason, manual_intake_key FROM channels WHERE id=%s", (channel_id,)
    ).fetchone()
    if existing and (not inline or existing["sheet_synced"] or existing["archive_reason"] or existing["manual_intake_key"]):
        return "Already in Leads or archived — use the existing record"
    metadata = channel_metadata(youtube, channel)
    topics = channel.get("topicDetails", {}).get("topicCategories", [])
    public_topics = [unquote(urlsplit(topic).path.rsplit("/", 1)[-1]).replace("_", " ") for topic in topics]
    niche = text(niche or (public_topics[-1] if public_topics else ""), 100)
    with db.conn.transaction():
        if inline:
            db.lock_transaction("sync-sheets")
        if not verify_input():
            return None
        if db.register_manual_lead(channel_id, metadata, email, niche, key):
            return REGISTERED
    return "Already recorded or address on hold — check the existing record"


def import_rows(db, sheets, youtube, report, *, deadline, limit, bind=None):
    inline = bind is not None
    start = 5 if inline else INTAKE_FIRST_ROW
    scan = "'Leads'!AA5:BH" if inline else f"'Leads'!{INTAKE_INPUTS}{start}:{INTAKE_KEY}{INTAKE_END_ROW}"
    options = {"valueRenderOption": "FORMULA"}
    rows = sheets.rows(scan, params=options)
    handled = 0
    for number, row in enumerate(rows, start):
        values = table_input(row) if inline else [str(value).strip() for value in (row + [""] * 4)[:4]]
        if not any(values):
            continue
        key = fingerprint("manual-lead-v1", values)
        if inline:
            key = INLINE_KEY_PREFIX + key
        receipt_column = 33 if inline else 5
        if len(row) > receipt_column and row[receipt_column] == key:
            continue
        if handled >= limit or (deadline is not None and time.monotonic() >= deadline):
            break
        handled += 1
        address = (f"'Leads'!AA{number}:AK{number}" if inline
                   else f"'Leads'!{INTAKE_INPUTS}{number}:CY{number}")

        def still_current():
            current = sheets.rows(address, params=options)
            if not current:
                return False
            found = table_input(current[0]) if inline else [str(value).strip() for value in (current[0] + [""] * 4)[:4]]
            return found == values

        try:
            status = import_one(db, youtube, values, key, still_current)
            metric = "pasted_leads_registered" if status == REGISTERED else "pasted_leads_already_recorded"
            receipt = key
            if inline and status == REGISTERED:
                outcome = bind(number, key, values, still_current)
                if outcome is None:
                    report[metric] = report.get(metric, 0) + 1
                    continue
                status, metric = outcome, "pasted_leads_already_recorded"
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
            if inline:
                sheets.put_batch([
                    {"range": f"'Leads'!BA{number}", "values": [[status]]},
                    {"range": f"'Leads'!BH{number}", "values": [[receipt]]},
                ])
            else:
                sheets.put(f"'Leads'!{INTAKE_STATUS}{number}:{INTAKE_KEY}{number}", [[status, receipt]])
            report[metric] = report.get(metric, 0) + 1
    return handled


def import_pasted_leads(db, sheets, youtube, report, *, deadline=None, limit=10, bind=None):
    if bind is not None and table_intake_ready(sheets):
        report["lead_table_checked"] = True
        limit -= import_rows(db, sheets, youtube, report, deadline=deadline, limit=limit, bind=bind)
    if limit > 0 and intake_ready(sheets):
        report["paste_area_checked"] = True
        import_rows(db, sheets, youtube, report, deadline=deadline, limit=limit)
