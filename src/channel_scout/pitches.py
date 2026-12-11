"""Abdullah's approved examples and the rules for choosing a pitch."""

from datetime import timedelta
import re
from statistics import median
from .domain import as_time, text

REELS = "https://drive.google.com/drive/folders/14DBjyaB-0oVjFWfB5VLy5lA0-zUdfc8V?usp=sharing"
LONG_FORM = "https://f.io/Rm2xZIUL"
CREDENTIALS = "I've worked with Robert Kiyosaki and Ken McElroy."
PITCH = {
    "Default": "I'm a video editor. I take care of the details, from spelling to delivery deadlines. "
    + CREDENTIALS,
    "Normal Uploads": "I can edit around your existing release schedule, from the first cut through captions and final delivery. "
    + CREDENTIALS,
    "Slow Uploads": "If editing is taking time away from the next upload, I can take the rough cut, revisions and finishing off your plate.",
    "Single Format": "I can help you try a second format using material you already have.",
}
TRIAL = "Happy to do a free 1-minute trial edit so you can see my work on your footage. Just send over a clip."


def template(category, channel, personal, sender):
    return (
        f"Hey {channel} team,\n\n{personal}\n\n{PITCH[category]}\n\n"
        f"Here's some of my recent work:\nReels: {REELS}\nLong-form: {LONG_FORM}\n\n"
        f"{TRIAL}\n\nCheers,\n{sender or 'Abdullah'}"
    )


def video_format(video):
    duration = re.fullmatch(
        r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", video.get("duration", "")
    )
    if not duration:
        return ""
    hours, minutes, seconds = (int(v or 0) for v in duration.groups())
    total = hours * 3600 + minutes * 60 + seconds
    if total > 180:
        return "Long-form"
    if total and re.search(r"(?<!\w)#shorts\b", video.get("title", ""), re.I):
        return "Shorts"
    return ""


def angle(lead, now):
    metadata = lead["metadata"]
    videos = metadata.get("recent_videos", [])
    formats = {video_format(v) for v in videos}
    reviewed = lead.get("reviewed_upload_format")
    fmt = reviewed if reviewed in {"Long-form", "Shorts"} else None
    if not fmt and len(videos) >= 3 and len(formats) == 1:
        fmt = next(iter(formats))
    if fmt:
        return (
            "Single Format",
            f"The reviewed format or recent sample is {fmt}. Suggest one concrete complementary edit.",
        )
    dates = set()
    for value in metadata.get("publications", []):
        try:
            stamp = as_time(value)
            if now - timedelta(days=90) <= stamp <= now:
                dates.add(stamp.date())
        except (TypeError, ValueError):
            continue
    ordered = sorted(dates)
    gaps = [(b - a).days for a, b in zip(ordered, ordered[1:])]
    if gaps and median(gaps) >= 21:
        return (
            "Slow Uploads",
            "Recent publications have multi-week gaps. Offer help with one specific editing task without guessing why.",
        )
    if len(gaps) >= 2 and max(gaps) <= 14:
        return (
            "Normal Uploads",
            "Recent releases are regular. Suggest an edit that fits the existing series.",
        )
    return (
        "Default",
        "Focus on one identifiable upload or channel topic and propose a concrete editing idea.",
    )


def video_packet(ids, descriptions, channel):
    videos = []
    for vid in ids:
        item = descriptions.get(vid, {})
        if item.get("channelId") == channel and item.get("title"):
            videos.append(
                {
                    "id": vid,
                    "title": text(item["title"], 150),
                    "description": text(item.get("description"), 600),
                    "duration": item.get("duration", ""),
                }
            )
    return videos


def client_example(category):
    intro = (
        "I'm a big fan of the channel, and I know you might already have a team, "
        "but I wanted to take a chance and reach out."
    )
    pitch = (
        "I'm a video editor, and working with me is different from the usual editor experience. "
        "I don't make spelling mistakes, I don't miss deadlines, and I don't bring the headaches editors tend to bring. "
        "I've worked with Robert Kiyosaki and Ken McElroy, which says a lot about the level of work I can deliver."
    )
    if category == "Slow Uploads":
        intro = "Shameless cold email incoming, so I'll keep it short. " + intro
        pitch = (
            "I'm a video editor, and I think a steadier upload schedule could get a lot more people finding you, "
            "since your viewers clearly care about what you make. I can take the editing off your plate so posting more doesn't mean working more."
        )
    if category == "Single Format":
        pitch = (
            "I'm a video editor, and I noticed you mostly stick to one format. Adding the other, whether that's shorts "
            "cut from your long-form or long-form to go with your shorts, could get a lot more people finding you. "
            "I can handle that side so it doesn't eat your time."
        )
    return template(
        category, "{{channel}}", intro + "\n\n{{personal}}", "Abdullah"
    ).replace(PITCH[category], pitch)
