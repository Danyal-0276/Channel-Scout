"""Build the discovery graph that looks up public channels and applies keyword filters."""

from datetime import timedelta
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ..domain import as_time, business_emails, classify, location_result, text
from ..integrations import ApiError
from ..pitches import video_packet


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
