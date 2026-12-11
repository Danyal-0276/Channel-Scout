"""Resolve a manually supplied YouTube reference and collect public channel evidence."""

import re
from urllib.parse import parse_qs, unquote, urlsplit

from ..domain import CHANNEL_ID, business_emails, text
from ..pitches import video_packet

_VIDEO_ID = re.compile(r"[\w-]{11}\Z", flags=re.ASCII)


_HANDLE = re.compile(r"@[\w.·-]{1,40}\Z")


_CHANNEL_PARTS = "snippet,statistics,contentDetails,topicDetails"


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
