"""Schedule due keyword searches and report the results of each discovery cycle."""

from collections import Counter
from datetime import datetime, timedelta, timezone

from ..domain import fingerprint, parse_keywords
from ..integrations import ApiError, KEYWORD_LAST
from .discovery import discovery_graph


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
