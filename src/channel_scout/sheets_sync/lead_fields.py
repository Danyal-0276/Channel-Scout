"""Translate stored lead and delivery state into the workbook's display columns."""

from ..domain import lead_priority

DELIVERY_HOLDS = {
    "daily_cap": "Queued — nightly limit reached",
    "next_check": "Queued — next scheduled check",
    "window_closed": "Queued — next nightly window",
    "gmail_backoff": "Queued — Gmail rate limit",
    "gmail_auth": "Queued — Gmail authorization error",
    "gmail_error": "Queued — Gmail error on previous attempt",
    "sender_paused": "Queued — sender paused",
    "ineligible": "Not sent — approval or lead is no longer eligible",
    "duplicate_recipient": "Not sent — this address already received outreach",
    "sheet_changed": "Not sent — address or draft changed in Sheets",
}


def outreach_status(lead, draft_ready):
    state = lead["send_status"]
    reason = lead.get("send_reason")
    if state == "Gmail Accepted":
        return "Sent"
    if state == "Needs Review":
        return "Needs Review — Gmail outcome uncertain"
    if state == "Rejected":
        if lead.get("retry_at"):
            if lead["attempt_count"] >= 3:
                return "Not sent — Gmail rate limit, retries exhausted"
            return "Retry queued — Gmail rate limit"
        problem = {
            "http_400": "Gmail rejected the message (400)",
            "http_401": "Gmail authorization failed (401)",
            "http_403": "Gmail denied permission (403)",
            "http_404": "Gmail mailbox or resource unavailable (404)",
            "reconciled_by_operator": "confirmed unsent by operator",
        }.get(reason, "Gmail rejected the request")
        return f"Not sent — {problem}"
    if state:
        return state
    return DELIVERY_HOLDS.get(
        lead.get("delivery_hold"), "Pending Approval" if draft_ready else ""
    )


def lead_row(lead):
    data = lead["metadata"]
    matches = lead["matches"]
    draft_ready = bool(
        data
        and not lead.get("archive_reason")
        and lead["draft_status"] == "Pending Approval"
        and lead["contact_email"] == lead["recipient"]
    )
    draft_id = str(lead["draft_id"]) if draft_ready else ""
    send = outreach_status(lead, draft_ready)
    area_status = set()
    for match in matches:
        criteria = match.get("criteria", {})
        area = ", ".join(
            value for value in (criteria.get("city"), criteria.get("country")) if value
        )
        if area:
            area_status.add((area, match.get("location_match", "Unverified")))
    areas = ", ".join(sorted({area for area, _ in area_status}))
    geography = " · ".join(f"{area}: {status}" for area, status in sorted(area_status))
    return [
        lead["id"],
        data.get("title", ""),
        f"https://www.youtube.com/channel/{lead['id']}" if data else "",
        lead.get("manual_niche")
        or ", ".join(
            sorted({match["niche"] for match in matches if match["niche"].strip()})
        )
        or lead.get("last_matched_niche")
        or "Uncategorized",
        ", ".join(sorted({match["query"] for match in matches})),
        ", ".join(sorted({match["mode"].title() + " search" for match in matches})),
        lead["reviewed_content_format"] or data.get("content_format", ""),
        lead["reviewed_upload_format"] or data.get("upload_format", ""),
        data.get("subscribers") if data.get("subscribers") is not None else "",
        data.get("country", ""),
        data.get("activity")
        or ", ".join(date[:10] for date in data.get("publications", [])),
        lead["selection"],
        lead["selection_reason"],
        lead["contact_status"],
        lead["contact_email"] or "",
        lead["contact_source"] or "",
        lead["draft_status"],
        send or "",
        lead["subject"] if draft_ready else "",
        lead["body"] if draft_ready else "",
        draft_id,
        lead["review_token"] if draft_ready else "",
        lead["sent_at"].isoformat() if send == "Sent" and lead["sent_at"] else "",
        areas,
        geography or ("Any location" if matches else ""),
        lead_priority(
            lead["selection"],
            lead["contact_status"],
            "Pending Approval" if draft_ready and send != "Sent" else "",
        ),
    ]
