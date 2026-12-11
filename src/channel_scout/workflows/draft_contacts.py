"""Resolve the draft recipient and reuse a ready version when its inputs still match."""

from uuid import uuid4

from ..domain import business_emails, fingerprint
from ..integrations import ApiError, SYSTEM_PROMPT, public_contact_urls
from .evidence import channel_evidence


def collect_contact(state, *, db, primary, fallback, offer, hosts, fetch, sender_name):
    lead = state["lead"]
    if lead.get("contact_status") == "Manual contact":
        email = lead["contact_email"]
        previous = db.latest_draft(lead["id"])
        unchanged = (
            previous
            and lead["draft_status"] == "Pending Approval"
            and previous["recipient"] == email
        )
        evidence = channel_evidence(lead["metadata"], include_titles=True)
        return {
            "email": email,
            "contact_status": "Manual contact",
            "evidence": evidence,
            "draft_key": f"{fingerprint(lead['id'], email, evidence, offer, sender_name)}:{uuid4()}",
            "status": "Pending Approval" if unchanged else "",
            "delay_hours": 24,
        }

    description = lead["metadata"].get("description", "")
    channel_url = f"https://www.youtube.com/channel/{lead['id']}"
    found = {email: channel_url for email in business_emails(description)}
    video_contact = lead["metadata"].get("video_public_contact")
    if not found and video_contact:
        found[video_contact["email"]] = video_contact["source"]
    contact_lookup_failed = False
    for url in public_contact_urls(description, hosts) if not found else []:
        try:
            for email in fetch(url):
                found[email] = url
        except ApiError:
            contact_lookup_failed = True
    if len(found) != 1:
        label = (
            "Conflicting contacts"
            if found
            else (
                "Contact lookup failed"
                if contact_lookup_failed
                else "No public email"
            )
        )
        return {
            "contact_status": label,
            "status": "Needs Review",
            "delay_hours": 1 if contact_lookup_failed else 168,
            "deferred": contact_lookup_failed,
        }
    email, source = next(iter(found.items()))
    evidence = channel_evidence(
        lead["metadata"],
        include_titles=bool(video_contact and source == video_contact["source"]),
    )
    previous = db.latest_draft(lead["id"])
    profile = (offer, sender_name) if sender_name else offer
    key = fingerprint(
        lead["id"],
        email,
        profile,
        evidence,
        SYSTEM_PROMPT,
        primary.provider,
        primary.model,
        fallback.model if fallback else "",
    )
    archive_updated = lead.get("archive_updated_at")
    if archive_updated:
        key = fingerprint(key, archive_updated.isoformat())
    reviewed_key = fingerprint(lead["id"], email, evidence) + ":"
    unchanged = (
        previous
        and (not archive_updated or previous["created_at"] > archive_updated)
        and (
            previous["fingerprint"] == key
            or (
                previous["provider"] == "human"
                and previous["fingerprint"].startswith(reviewed_key)
            )
        )
    )
    status = (
        "Needs Review" if not evidence else "Pending Approval" if unchanged else ""
    )
    return {
        "email": email,
        "source": source,
        "contact_status": "Verified public contact",
        "evidence": evidence,
        "draft_key": key,
        "status": status,
        "delay_hours": 24,
    }
