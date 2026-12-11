"""Select due leads, fill missing video context, and run drafting within the cycle budget."""

import time
from datetime import datetime, timezone

from ..integrations import ApiError
from ..pitches import video_packet
from .drafting import drafting_graph


def run_drafting(
    db,
    primary,
    fallback,
    offer,
    approved_hosts,
    limit,
    report,
    refresh=False,
    *,
    sender_name="",
    cycle_deadline=None,
    personalized=False,
    scope="all",
    youtube=None,
):
    graph = drafting_graph(
        db,
        primary,
        fallback,
        offer,
        approved_hosts,
        datetime.now(timezone.utc),
        sender_name=sender_name,
        personalized=personalized,
    )
    if scope in {"manual", "existing"} or cycle_deadline is None:
        leads = db.drafting_queue(limit, refresh, scope=scope)
    else:
        ready = db.drafting_queue(None, refresh, contact_ready=True, scope=scope)
        leads = ready + db.drafting_queue(
            limit, refresh, contact_ready=False, scope=scope
        )
        report["contact_ready_in_queue"] = len(ready)
    for offset, lead in enumerate(leads):
        if cycle_deadline is not None and time.monotonic() >= cycle_deadline:
            report["drafts_waiting_for_next_cycle"] = len(leads) - offset
            report["deferred"] = report.get("deferred", 0) + len(leads) - offset
            break
        if youtube and not lead["metadata"].get("recent_upload_titles"):
            try:
                channels = youtube.channels([lead["id"]])
                playlist = next(
                    (
                        c.get("contentDetails", {})
                        .get("relatedPlaylists", {})
                        .get("uploads")
                        for c in channels
                        if c["id"] == lead["id"]
                    ),
                    None,
                )
                if playlist:
                    dates, _, titles, ids = youtube.uploads(playlist, page_limit=1)
                    videos = video_packet(
                        ids, youtube.public_video_descriptions(ids), lead["id"]
                    )
                    lead = {
                        **lead,
                        "metadata": {
                            **lead["metadata"],
                            "recent_upload_titles": titles,
                            "publications": dates[:4],
                            "recent_videos": videos,
                        },
                    }
            except ApiError:
                report["video_context_unavailable"] = (
                    report.get("video_context_unavailable", 0) + 1
                )
        result = graph.invoke({"lead": lead})
        for name, matches in (
            (
                "manual_drafts_created",
                "output" in result and result["contact_status"] == "Manual contact",
            ),
            (
                "public_drafts_created",
                "output" in result
                and result["contact_status"] == "Verified public contact",
            ),
            (
                "verified_contacts",
                result["contact_status"] == "Verified public contact",
            ),
            ("drafts_created", "output" in result),
            ("needs_review", result["status"] == "Needs Review"),
            ("deferred", result.get("deferred", False)),
        ):
            report[name] = report.get(name, 0) + int(matches)
