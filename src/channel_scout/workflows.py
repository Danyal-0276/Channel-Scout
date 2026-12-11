import json
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from .pitches import angle, client_example, template, video_packet
from .domain import (
    BUSINESS_EMAIL,
    URL,
    business_emails,
    classify,
    as_time,
    fingerprint,
    location_result,
    parse_keywords,
    place_text,
    text,
    validate_draft,
)
from .integrations import (
    ApiError,
    KEYWORD_LAST,
    SYSTEM_PROMPT,
    public_contact_urls,
    read_contact_page,
)


class DiscoveryState(TypedDict, total=False):
    keyword: dict
    pages: int
    matches: dict
    raw_hits: int
    candidates: list[dict]
    records: list[dict]
    new_ids: set[str]


def repeated_video_contact(channel_id, video_ids, descriptions):
    matches = {}
    for video_id in video_ids:
        video = descriptions.get(video_id, {})
        if video.get("channelId") != channel_id:
            continue
        addresses = business_emails(str(video.get("description") or ""))
        if len(addresses) > 1:
            return None
        if addresses:
            email = next(iter(addresses))
            matches.setdefault(email, []).append(video_id)
    if len(matches) == 1:
        email, sources = next(iter(matches.items()))
        if len(sources) >= 2:
            return {
                "email": email,
                "source": f"https://www.youtube.com/watch?v={sources[0]}",
            }
    return None


def discovery_graph(db, youtube, activity_enabled, now):
    def search(state):
        matches, hits = youtube.search(state["keyword"], state["pages"])
        return {"matches": matches, "raw_hits": hits}

    def metadata(state):
        return {"candidates": youtube.channels(list(state["matches"]))}

    def filter_channels(state):
        records = []
        video_candidates = {}
        criteria = state["keyword"].get("criteria", {})
        for item in state["candidates"]:
            channel_id = item["id"]
            if channel_id not in state["matches"]:
                continue
            snippet = item.get("snippet", {})
            statistics = item.get("statistics", {})
            count = statistics.get("subscriberCount")
            subscribers = int(count) if str(count).isdecimal() else None
            country = text(snippet.get("country"), 2).upper()
            description = str(snippet.get("description") or "")[:5000]
            location, location_reason = location_result(country, description, criteria)
            selection, reason = classify(
                subscribers,
                statistics.get("hiddenSubscriberCount", False),
                country,
                "",
                False,
                criteria,
            )
            if location == "Outside target":
                selection, reason = "Excluded", location_reason
            elif location == "Unverified" and selection != "Excluded":
                selection = (
                    "Excluded"
                    if criteria.get("location_policy") == "confirmed only"
                    else "Needs Review"
                )
                reason = location_reason
            elif selection == "Qualified" and location_reason:
                reason = location_reason
            playlist = (
                item.get("contentDetails", {})
                .get("relatedPlaylists", {})
                .get("uploads")
            )
            complete = False
            publishes, upload_titles, upload_ids = [], [], []
            if playlist and (
                selection == "Qualified"
                or (activity_enabled and selection != "Excluded")
            ):
                try:
                    publishes, complete, upload_titles, upload_ids = youtube.uploads(
                        playlist, page_limit=3 if activity_enabled else 1
                    )
                except ApiError as error:
                    if error.code in {
                        "daily_quota",
                        "job_deadline",
                    } or error.status in {401, 403}:
                        raise
                except ValueError:
                    publishes = []
            if selection != "Excluded" and activity_enabled:
                dated_uploads = []
                for published in publishes:
                    try:
                        stamp = as_time(published)
                    except ValueError:
                        complete = False
                        continue
                    if stamp.tzinfo is None:
                        complete = False
                    elif stamp <= now:
                        dated_uploads.append((stamp, published))
                dated_uploads.sort(reverse=True)
                publishes = [published for _, published in dated_uploads]
                if not dated_uploads or dated_uploads[0][0] < now - timedelta(days=90):
                    selection = "Excluded"
                    reason = (
                        "no_recent_uploads" if complete else "upload_history_incomplete"
                    )
            details = {
                "title": text(snippet.get("title"), 150),
                "description": description,
                "country": country,
                "subscribers": subscribers,
                "publications": publishes[:4],
                "recent_upload_titles": upload_titles,
                "content_format": "Unknown",
                "upload_format": "Unknown",
            }
            addresses = (
                business_emails(description) if selection != "Excluded" else set()
            )
            public_email = next(iter(addresses)) if len(addresses) == 1 else None
            if selection == "Qualified" and upload_ids:
                video_candidates[channel_id] = upload_ids
            records.append(
                dict(
                    id=channel_id,
                    metadata=details,
                    selection=selection,
                    reason=reason,
                    match=state["matches"][channel_id],
                    location_match=location,
                    public_email=public_email,
                )
            )
        if video_candidates:
            ids = list(
                dict.fromkeys(
                    video for group in video_candidates.values() for video in group
                )
            )
            descriptions = youtube.public_video_descriptions(ids)
            for row in records:
                contact = repeated_video_contact(
                    row["id"], video_candidates.get(row["id"], []), descriptions
                )
                row["metadata"]["recent_videos"] = video_packet(
                    video_candidates.get(row["id"], []), descriptions, row["id"]
                )
                if contact and not business_emails(row["metadata"]["description"]):
                    row["public_email"] = contact["email"]
                    row["public_email_source"] = contact["source"]
                    row["metadata"]["video_public_contact"] = contact
        return {"records": records}

    def persist(state):
        return {"new_ids": db.ingest(state["keyword"], state["records"])}

    graph = StateGraph(DiscoveryState)
    for name, node in (
        ("search", search),
        ("metadata", metadata),
        ("filter", filter_channels),
        ("persist", persist),
    ):
        graph.add_node(name, node)
    graph.add_edge(START, "search")
    graph.add_edge("search", "metadata")
    graph.add_edge("metadata", "filter")
    graph.add_edge("filter", "persist")
    graph.add_edge("persist", END)
    return graph.compile()


def run_discovery(
    db, sheets, youtube, activity_enabled, limit, report, *, rolling=False, now=None
):
    now = now or datetime.now(timezone.utc)
    keywords, invalid = parse_keywords(sheets.rows(f"'Keywords'!A1:{KEYWORD_LAST}"))
    due = db.keywords(keywords)
    if rolling:
        # 72 normal slots and up to 12 extra searches leave room in the 90-call daily budget.
        extra_search_slot = now.hour % 2 == 0 and now.minute < 20
        limit = min(limit, 2 if extra_search_slot else 1)
    modes = Counter(
        (row["niche"].casefold(), row["query"].casefold(), fingerprint(row["criteria"]))
        for row in keywords
    )
    graph = discovery_graph(db, youtube, activity_enabled, now)
    totals = {}
    raw = deferred = errors = 0
    new = set()
    public_contacts = set()
    details = []
    rank = {"Excluded": 0, "Needs Review": 1, "Qualified": 2}
    for keyword in due[:limit]:
        pair = (
            keyword["niche"].casefold(),
            keyword["query"].casefold(),
            fingerprint(keyword["criteria"]),
        )
        pages = 3 if modes[pair] == 1 else 2 if keyword["mode"] == "channel" else 1
        if rolling:
            pages = 1
            keyword = {**keyword, "recent_first": keyword["mode"] == "video"}
        try:
            result = graph.invoke({"keyword": keyword, "pages": pages})
        except ApiError as error:
            if error.code in {"daily_quota", "job_deadline"}:
                deferred += 1
                break
            if error.status in {400, 401, 403} and not error.retryable:
                raise
            errors += 1
            delay = max(
                error.delay, min(3600, 15 * 60 * 2 ** min(keyword["failures"], 3))
            )
            db.schedule_keyword(keyword["id"], now + timedelta(seconds=delay), False)
            details.append({"keyword_id": keyword["id"], "error": error.code})
            continue
        refresh_interval = timedelta(minutes=19) if rolling else timedelta(days=1)
        db.schedule_keyword(keyword["id"], now + refresh_interval, True)
        raw += result["raw_hits"]
        new.update(result["new_ids"])
        results = Counter(row["selection"] for row in result["records"])
        for row in result["records"]:
            if row["public_email"]:
                public_contacts.add(row["id"])
            if rank[row["selection"]] >= rank[totals.get(row["id"], "Excluded")]:
                totals[row["id"]] = row["selection"]
        details.append(
            {
                "niche": keyword["niche"],
                "keyword": keyword["query"],
                "mode": keyword["mode"],
                "criteria": keyword["criteria"],
                "raw_hits": result["raw_hits"],
                "unique_candidates": len(result["matches"]),
                "not_available": len(result["matches"]) - len(result["records"]),
                "reasons": dict(Counter(row["reason"] for row in result["records"])),
                **results,
            }
        )
    result = Counter(totals.values())
    report.update(
        raw_hits=raw,
        unique_channels=len(totals),
        qualified=result["Qualified"],
        needs_review=result["Needs Review"],
        excluded=result["Excluded"],
        new_leads=len(new),
        verified_contacts=len(public_contacts),
        new_public_contacts=len(new & public_contacts),
        already_known=max(0, result["Qualified"] - len(new)),
        errors=errors + invalid,
        deferred=deferred + (0 if rolling else max(0, len(due) - limit)),
        keywords_waiting=max(0, len(due) - limit) if rolling else 0,
        keywords=details,
    )


class DraftState(TypedDict, total=False):
    lead: dict
    email: str
    source: str
    contact_status: str
    evidence: dict[str, str]
    draft_key: str
    status: str
    output: dict
    category: str
    provider: str
    model: str
    delay_hours: float
    deferred: bool


def evidence_packet(description):
    clean = BUSINESS_EMAIL.sub(
        "[address removed]", URL.sub("[link removed]", description)
    )
    result = {}
    for snippet in re.split(r"[\n]+", clean):
        snippet = text(snippet, 320)
        if len(snippet.split()) >= 6:
            result[f"source-{len(result) + 1}"] = snippet
        if len(result) >= 4:
            break
    return result


def channel_evidence(metadata, *, include_titles=False):
    description = evidence_packet(metadata.get("description", ""))
    if not include_titles:
        return description
    excerpts = [
        "Public upload title: " + title
        for entry in metadata.get("recent_upload_titles", [])[:2]
        if len((title := text(BUSINESS_EMAIL.sub("", URL.sub("", entry)), 150)).split())
        >= 3
    ]
    excerpts.extend(description.values())
    return {f"source-{i}": excerpt for i, excerpt in enumerate(excerpts[:4], 1)}


def grounded_opening(output, evidence):
    opening = re.sub(
        r"^(?:hi|hello|hey|dear)\b[^\n]*\n+",
        "",
        output.body.lstrip(),
        flags=re.IGNORECASE,
    )
    observed = " ".join(re.findall(r"\w+", place_text(opening[:320])))
    boilerplate = {
        "welcome",
        "please",
        "subscribe",
        "channel",
        "youtube",
        "video",
        "videos",
        "latest",
        "thanks",
        "watching",
        "content",
        "here",
        "this",
        "your",
        "with",
        "from",
        "link",
        "address",
        "removed",
    }
    for source in output.evidence_ids:
        words = re.findall(
            r"\w+", place_text(evidence[source].removeprefix("Public upload title: "))
        )
        for phrase in zip(words, words[1:], words[2:]):
            if (
                len(
                    {
                        word
                        for word in phrase
                        if len(word) >= 4 and word not in boilerplate
                    }
                )
                >= 2
                and f" {' '.join(phrase)} " in f" {observed} "
            ):
                return True
    return False


def drafting_graph(
    db,
    primary,
    fallback,
    offer,
    hosts,
    now,
    fetch=read_contact_page,
    *,
    sender_name="",
    personalized=False,
):
    def contact(state):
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

    def prepare(state):
        if personalized:
            lead = state["lead"]
            if lead.get("draft_status") == "Pending Approval" and lead.get(
                "contact_email"
            ):
                prior = db.latest_draft(lead["id"])
                archived_at = lead.get("archive_updated_at")
                if (
                    prior
                    and prior["recipient"] == lead["contact_email"]
                    and (not archived_at or prior["created_at"] > archived_at)
                ):
                    return {
                        "email": lead["contact_email"],
                        "source": lead.get("contact_source"),
                        "contact_status": lead["contact_status"],
                        "status": "Pending Approval",
                        "delay_hours": 24,
                    }
        lead = state["lead"]
        if (
            personalized
            and lead.get("contact_status") == "Verified public contact"
            and lead.get("contact_email")
            and lead.get("contact_source")
        ):
            packet = {
                "email": lead["contact_email"],
                "source": lead["contact_source"],
                "contact_status": "Verified public contact",
                "delay_hours": 24,
            }
        else:
            packet = contact(state)
        if not personalized or not packet.get("email"):
            return packet
        lead = state["lead"]
        metadata = lead["metadata"]
        category, guidance = angle(lead, now)
        evidence = channel_evidence(metadata, include_titles=True)
        for video in metadata.get("recent_videos", [])[:3]:
            title = text(video["title"], 150)
            excerpts = list(evidence_packet(video.get("description", "")).values())
            evidence["video-" + video["id"]] = text(
                title + ". " + " ".join(excerpts[:1]), 430
            )
        key = fingerprint(
            "channel-pitch-v1",
            category,
            guidance,
            evidence,
            metadata.get("title"),
            sender_name,
            offer,
            lead["id"],
            packet["email"],
            str(lead.get("archive_updated_at")),
        )
        key = f"pitch-v1:{category}:{key}"
        prior = db.latest_draft(lead["id"])
        status = (
            "Pending Approval"
            if prior and prior["fingerprint"] in {key, key + ":reviewed"}
            else ""
        )
        packet.update(
            evidence=evidence,
            draft_key=key,
            category=category,
            status=status if evidence else "Needs Review",
        )
        return packet

    def manual_template(channel):
        channel = text(
            channel.replace("[address removed]", "").replace("[link removed]", ""), 100
        )
        greet = f"Hi {channel} team," if channel else "Hi there,"
        body = (
            f"{greet}\n\nI offer video editing for YouTube creators. "
            "If you're looking for editing support for an upcoming video, "
            "would you be open to seeing a sample of my work?"
        )
        if sender_name:
            body += f"\n\n{sender_name}"
        evidence = {"source-1": channel or "YouTube channel"}
        output = validate_draft(
            json.dumps(
                {
                    "status": "draft",
                    "subject": "Video editing for your YouTube channel",
                    "body": body,
                    "evidence_ids": ["source-1"],
                }
            ),
            evidence,
        )
        return {
            "output": output.model_dump(),
            "provider": "template",
            "model": "manual-email-v1",
            "status": "Pending Approval",
        }

    def generate(state):
        if personalized:
            category, guidance = angle(state["lead"], now)
            channel = text(
                BUSINESS_EMAIL.sub(
                    "", URL.sub("", state["lead"]["metadata"].get("title", ""))
                ),
                100,
            )
            evidence = state["evidence"]
            for attempt, model in enumerate((primary, fallback or primary)):
                try:
                    raw = model.draft(
                        offer,
                        channel,
                        evidence,
                        example=client_example(category),
                        category=category,
                        guidance=guidance,
                    )
                    output = validate_draft(raw, evidence)
                    if (
                        output.status != "draft"
                        or not grounded_opening(output, evidence)
                        or len(output.body) > 650
                    ):
                        continue
                    output.body = template(
                        category, channel, output.body.strip(), sender_name
                    )
                    return {
                        "output": output.model_dump(),
                        "provider": model.provider,
                        "model": model.model,
                        "status": "Pending Approval",
                    }
                except ApiError as error:
                    if error.status == 400:
                        continue
                    if error.retryable and not fallback:
                        if (
                            error.code == "rate_limited"
                            and attempt == 0
                            and 0 < error.delay <= 45
                        ):
                            time.sleep(error.delay + 1)
                            continue
                        break
                    if not error.retryable:
                        raise
                except ValueError:
                    continue
            # Keep a reviewable, grounded draft when the model abstains or is throttled.
            for source, snippet in evidence.items():
                if not snippet.startswith("Public upload title: "):
                    continue
                title = snippet.removeprefix("Public upload title: ").strip()
                idea = {
                    "Single Format": "I could use that topic for a companion cut in a second format, with its own opening.",
                    "Slow Uploads": "I could turn a focused section on that topic into a standalone cut between releases.",
                    "Normal Uploads": "I could build a repeatable opening around the episode question for the next installment.",
                    "Default": "I could open a sample edit with the question behind that title, then cut directly to the explanation.",
                }[category]
                personal = f'Your upload "{title}" caught my attention. {idea}'
                try:
                    output = validate_draft(
                        json.dumps(
                            {
                                "status": "draft",
                                "subject": text(f"An edit idea for {title}", 95),
                                "body": personal,
                                "evidence_ids": [source],
                            }
                        ),
                        evidence,
                    )
                except ValueError:
                    continue
                output.body = template(category, channel, personal, sender_name)
                return {
                    "output": output.model_dump(),
                    "provider": "template",
                    "model": "grounded-title-v1",
                    "status": "Pending Approval",
                }
            return {"status": "Needs Review", "delay_hours": 12}
        model = primary
        channel = text(
            BUSINESS_EMAIL.sub(
                "[address removed]",
                URL.sub("[link removed]", state["lead"]["metadata"].get("title", "")),
            ),
            150,
        )
        manual = state["contact_status"] == "Manual contact"

        def unready():
            return manual_template(channel) if manual else {"status": "Needs Review"}

        if manual and not state["evidence"]:
            return unready()
        tries = 0
        while tries < 2:
            tries += 1
            try:
                raw = (
                    model.draft(offer, channel, state["evidence"], manual=True)
                    if manual
                    else model.draft(offer, channel, state["evidence"])
                )
            except ApiError as error:
                if not error.retryable:
                    if manual:
                        return unready()
                    raise
                if tries == 1 and fallback:
                    model = fallback
                    continue
                if manual:
                    return unready()
                return {
                    "status": "Draft deferred",
                    "deferred": True,
                    "delay_hours": max(1, error.delay / 3600),
                }
            try:
                output = validate_draft(raw, state["evidence"])
            except ValidationError:
                if tries == 1:
                    continue
                return unready()
            except ValueError:
                return unready()
            if output.status == "abstain":
                return unready()
            if manual and not grounded_opening(output, state["evidence"]):
                if tries == 1:
                    continue
                return unready()
            if sender_name:
                output.body = f"{output.body.rstrip()}\n\n{sender_name}"
                try:
                    output = validate_draft(output.model_dump_json(), state["evidence"])
                except ValueError:
                    return unready()
            return {
                "output": output.model_dump(),
                "provider": model.provider,
                "model": model.model,
                "status": "Pending Approval",
            }
        return unready()

    def persist(state):
        from .domain import DraftOutput

        channel_id = state["lead"]["id"]
        with db.conn.transaction():
            if personalized:
                db.lock_transaction("delivery")
                current = db.execute(
                    "SELECT contact_email,archive_reason FROM channels WHERE id=%s FOR UPDATE",
                    (channel_id,),
                ).fetchone()
                if current["archive_reason"] or current["contact_email"] != state[
                    "lead"
                ].get("contact_email"):
                    return {}
                if db.execute(
                    "SELECT 1 FROM send_attempts WHERE channel_id=%s AND status<>'Rejected'",
                    (channel_id,),
                ).fetchone():
                    return {}
            if "output" in state:
                db.save_draft(
                    channel_id,
                    state["email"],
                    DraftOutput.model_validate(state["output"]),
                    state["draft_key"],
                    state["provider"],
                    state["model"],
                )
            db.draft_result(
                channel_id,
                state.get("email"),
                state.get("source"),
                state["contact_status"],
                state["status"],
                now + timedelta(hours=state.get("delay_hours", 24)),
            )
        return {}

    graph = StateGraph(DraftState)
    graph.add_node("contact", prepare)
    graph.add_node("generate", generate)
    graph.add_node("persist", persist)
    graph.add_edge(START, "contact")
    graph.add_conditional_edges(
        "contact",
        lambda state: "persist" if state["status"] else "generate",
        {"persist": "persist", "generate": "generate"},
    )
    graph.add_edge("generate", "persist")
    graph.add_edge("persist", END)
    return graph.compile()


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
