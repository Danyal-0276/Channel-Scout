import time
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from types import SimpleNamespace

from channel_scout.config import Settings
from channel_scout.db import Database
from channel_scout.domain import DraftOutput
from channel_scout.integrations import ApiError, INLINE_APPROVAL_EVIDENCE, LEAD_HEADERS, RUN_HEADERS
from channel_scout.manual_intake import INLINE_INPUT_HEADER, INTAKE_HEADERS, REGISTERED, import_pasted_leads, resolve_channel
from channel_scout.outreach import reviewed_snapshot, run_sender
from channel_scout.sheets_sync import (INLINE_EMAIL_FORMULA, MANUAL_EMAIL_HEADER, import_manual_emails,
                                      bind_pasted_lead, lead_row, sync_sheets)
from channel_scout.workflows import run_discovery, run_drafting


@pytest.fixture
def postgres():
    if os.environ.get("CHANNELSCOUT_TEST_POSTGRES") != "1":
        pytest.skip("Set CHANNELSCOUT_TEST_POSTGRES=1 to run PostgreSQL integration tests.")
    parameters = Settings(Path.cwd()).postgres(maintenance=True)
    schema = f"scout_test_{uuid4().hex}"
    with psycopg.connect(**parameters, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        config = {**parameters, "options": f"-c search_path={schema}"}
        try:
            with Database(config) as db:
                db.migrate(Path("migrations").glob("*.sql"))
                yield db, config
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def lead(id_):
    return {"id": id_, "metadata": {"title": "Synthetic channel", "subscribers": 2000},
            "selection": "Qualified", "reason": "passed_filters", "match": None}


def add_draft(db, channel, recipient, version):
    output = DraftOutput(status="draft", subject=f"Subject {version}", body="Synthetic draft", evidence_ids=["source-1"])
    draft_id = db.save_draft(channel, recipient, output, version, "fixture", "stub")
    db.draft_result(channel, recipient, "https://example.com", "Verified public contact", "Pending Approval",
                    datetime.now(timezone.utc))
    return draft_id


@pytest.mark.postgres
def test_replay_approvals_and_concurrent_claims(postgres):
    db, settings = postgres
    keyword = {"id": "keyword", "niche": "Business", "query": "podcast", "mode": "channel", "target_format": ""}
    db.keywords([keyword])
    one, two = "UC" + "A"*22, "UC" + "B"*22
    assert db.ingest(keyword, [lead(one), lead(two)]) == {one, two}
    assert db.ingest(keyword, [lead(one)]) == set()
    assert db.execute("SELECT count(*) AS count FROM channel_matches").fetchone()["count"] == 2
    recipient = "test@example.com"
    obsolete = add_draft(db, one, recipient, "old")
    one_id = add_draft(db, one, recipient, "new")
    two_id = add_draft(db, two, recipient, "first")
    first = db.latest_draft(one)
    second = db.latest_draft(two)
    approve = {item["id"]: {"token": item["review_token"], "evidence": "Synthetic opt-in"}
               for item in [first, second]}
    db.import_approvals(approve)
    approved_at = db.execute("SELECT approved_at FROM approvals WHERE draft_id=%s", (one_id,)).fetchone()["approved_at"]
    db.import_approvals(approve)
    assert db.execute("SELECT approved_at FROM approvals WHERE draft_id=%s", (one_id,)).fetchone()["approved_at"] == approved_at
    assert db.eligible(obsolete, 7) is None
    assert db.claim(one_id, 7, 5) is None
    db.enable_sender(True)

    def attempt(draft_id):
        with Database(settings) as worker:
            return worker.claim(draft_id, 7, 5)

    with ThreadPoolExecutor(2) as executor:
        claims = [claim for claim in executor.map(attempt, (one_id, two_id)) if claim]
    assert len(claims) == 1
    winning_id = claims[0][0]["id"]
    db.finish_send(winning_id, "Needs Review", reason="network_error")
    assert db.claim(one_id, 7, 5) is None and db.claim(two_id, 7, 5) is None
    db.resolve_send(winning_id, "confirmed-gmail-id")
    assert db.execute("SELECT status FROM send_attempts").fetchone()["status"] == "Gmail Accepted"
    winner = next(item for item in db.pending_channels(None) if item["draft_id"] == winning_id)
    assert winner["sent_at"] is None  # An operator confirmation does not contain the original send time.
    losing_id = two_id if winning_id == one_id else one_id
    assert db.accepted_delivery_reasons([winning_id, losing_id]) == {
        winning_id: "already_sent", losing_id: "duplicate_recipient",
    }
    db.import_approvals({})
    assert db.execute("SELECT count(*) AS count FROM approvals WHERE revoked_at IS NOT NULL").fetchone()["count"] == 2


@pytest.mark.postgres
def test_sheet_archive_keeps_history_and_requires_fresh_approval(postgres):
    db, _ = postgres
    keyword = {"id": "keyword", "niche": "Business", "query": "podcast", "mode": "channel", "target_format": ""}
    channel = "UC" + "A" * 22
    db.keywords([keyword])
    db.ingest(keyword, [lead(channel)])
    recipient = "test@example.com"
    draft_id = add_draft(db, channel, recipient, "before-archive")
    draft = {**db.latest_draft(channel), "contact_status": "Verified public contact"}
    approval = {"token": draft["review_token"], "evidence": "Synthetic opt-in"}
    db.import_approvals({draft_id: approval})
    assert db.eligible(draft_id, 7)

    class ReviewSheet(SheetFixture):
        filter = {
            "range": {"sheetId": 1, "startRowIndex": 3, "startColumnIndex": 26},
            "filterSpecs": [{"columnIndex": 26, "filterCriteria": {
                "hiddenValues": ["Archive — No reply"],
            }}],
        }
        updates = []

        def metadata(self):
            return {"sheets": [{"properties": {"title": "Leads", "sheetId": 1},
                                "basicFilter": self.filter}]}

        def batch_update(self, requests):
            self.updates.extend(requests)

        def rows(self, address, **kwargs):
            if address == "'Leads'!A4:BK4":
                return [[""] * 26 + ["Lead action"]]
            if address == "'Leads'!AA5:AK":
                return [[self.action, "", "", "", channel, "", "", "", "", "", INLINE_EMAIL_FORMULA]]
            if address == "'Leads'!BC5:BG5":
                return [[self.subject, str(draft_id), draft["review_token"], "", draft["body"]]]
            return super().rows(address, **kwargs)

    sheet = ReviewSheet()
    sheet.tabs["Leads"].append(lead_row(db.pending_channels(None)[0]))
    sheet.action = "Active"
    assert reviewed_snapshot(sheet, draft, approval)
    inline = {**approval, "evidence": INLINE_APPROVAL_EVIDENCE}
    sheet.subject = draft["subject"]
    assert reviewed_snapshot(sheet, draft, inline)
    sheet.subject = "A subject the sender never prepared"
    assert not reviewed_snapshot(sheet, draft, inline)
    sheet.action = "Archive \u2014 No reply"
    assert not reviewed_snapshot(sheet, draft, approval)
    report = {}
    sync_sheets(db, sheet, 10, report, existing_only=True)
    assert report["lead_actions_synced"] == 1
    assert sheet.updates == [{"setBasicFilter": {"filter": sheet.filter}}]
    assert db.archived_channels([channel]) == {channel: "No reply"}
    assert db.drafting_queue(10, refresh=True) == []
    assert db.eligible(draft_id, 7) is None
    assert db.ingest(keyword, [lead(channel)]) == set()
    assert db.archived_channels([channel]) == {channel: "No reply"}
    assert db.latest_draft(channel)["id"] == draft_id

    sheet.action = "Active"
    import_manual_emails(db, sheet)
    assert db.archived_channels([channel]) == {}
    assert db.drafting_queue(10)[0]["id"] == channel
    assert db.eligible(draft_id, 7) is None
    new_id = add_draft(db, channel, recipient, "after-archive")
    assert db.eligible(new_id, 7) is None
    db.import_approvals({new_id: {"token": db.latest_draft(channel)["review_token"], "evidence": "Synthetic opt-in"}})
    assert db.eligible(new_id, 7)


class SheetFixture:
    def __init__(self):
        self.tabs = {"Keywords": [["Niche", "Keyword", "Enabled"], ["Finance", "Podcast", True]],
                     "Leads": [LEAD_HEADERS], "Run Log": [RUN_HEADERS]}
        self.fail_append = False
        self.approvals = []

    def verified_approvals(self):
        return self.approvals

    def rows(self, address, **kwargs):
        if 'BI4' in address:
            return []
        tab, cells = address.replace("'", "").split("!")
        start = int("".join(x for x in cells.split(":")[0] if x.isdecimal()) or 1)
        if ":" not in cells:
            rows = self.tabs[tab][start-1:start]
            return [row[:1] for row in rows]
        end = cells.split(":")[1]
        stop = int("".join(x for x in end if x.isdecimal()) or len(self.tabs[tab]))
        if end.startswith("A"):
            return [row[:1] for row in self.tabs[tab][start-1:stop]]
        return self.tabs[tab][start-1:stop]

    def ensure_rows(self, tab, minimum):
        assert minimum >= 2 and tab in self.tabs

    def put(self, address, values):
        tab, cells = address.replace("'", "").split("!")
        index = int("".join(x for x in cells.split(":")[0] if x.isdecimal())) - 1
        self.tabs[tab][index:index + len(values)] = values

    def put_batch(self, rows):
        for row in rows:
            self.put(row["range"], row["values"])

    def append(self, address, values):
        tab, _ = address.replace("'", "").split("!")
        first = len(self.tabs[tab]) + 1
        self.tabs[tab].extend(values)
        if self.fail_append:
            self.fail_append = False
            raise ApiError("sheets", "network_error")
        return {"updates": {"updatedRange": f"'{tab}'!A{first}:W{len(self.tabs[tab])}"}}


class YouTubeFixture:
    def search(self, keyword, pages):
        assert pages == 3
        return {"UC" + "C"*22: None}, 1

    def channels(self, ids):
        return [{"id": ids[0], "snippet": {"title": "Finance Talk",
                 "description": "We interview independent financial planners about retirement planning.\n"
                                "For business inquiries: booking@example.com"},
                 "statistics": {"subscriberCount": "2000"}}]


@pytest.mark.postgres
def test_end_to_end_discovery_with_ambiguous_sheet_write(postgres):
    db, _ = postgres
    sheet = SheetFixture()
    with db.job("discover") as report:
        run_discovery(db, sheet, YouTubeFixture(), False, 10, report)
    assert report["new_leads"] == 1 and report["verified_contacts"] == 1
    sheet.fail_append = True
    with pytest.raises(ApiError, match="network_error"):
        sync_sheets(db, sheet, 10, {})
    sync_sheets(db, sheet, 10, {})
    assert len(sheet.tabs["Leads"]) == len(sheet.tabs["Run Log"]) == 2
    assert sheet.tabs["Leads"][0] == LEAD_HEADERS
    projected = dict(zip(LEAD_HEADERS, sheet.tabs["Leads"][1]))
    assert projected["Selection Status"] == "Qualified"
    assert projected["Contact Email"] == "booking@example.com"
    assert projected["Priority"] == "High"
    with db.job("discover") as report:
        run_discovery(db, sheet, YouTubeFixture(), False, 10, report)
    assert report["raw_hits"] == 0
    assert db.pending_channels(10) == []


@pytest.mark.postgres
def test_quota_bucket_blocks_at_configured_cap(postgres):
    db, _ = postgres
    db.reserve("search", 1)
    with pytest.raises(ApiError, match="daily_quota"):
        db.reserve("search", 1)
    db.reserve("general", 1)


@pytest.mark.postgres
def test_each_area_has_an_independent_match_and_disabling_a_row_recomputes_priority(postgres):
    db, _ = postgres
    toronto = {"id": "toronto", "niche": "Property", "query": "Podcast", "mode": "channel",
               "target_format": "", "criteria": {"country": "CA", "city": "Toronto"}}
    seattle = {**toronto, "id": "seattle", "criteria": {"country": "US", "city": "Seattle"}}
    db.keywords([toronto, seattle])
    channel_id = "UC" + "E" * 22
    channel = lead(channel_id)
    db.ingest(toronto, [{**channel, "reason": "explicit_city_statement", "location_match": "City stated"}])
    db.ingest(seattle, [{**channel, "selection": "Excluded", "reason": "country_mismatch",
                         "location_match": "Outside target"}])
    entries = db.pending_channels(10)
    assert len(entries) == 1 and entries[0]["selection"] == "Qualified"
    assert {match["location_match"] for match in entries[0]["matches"]} == {"City stated", "Outside target"}
    db.execute("UPDATE channel_matches SET matched_at=now()-interval '30 days' WHERE keyword_id='toronto'")
    db.expire_metadata()
    assert db.pending_channels(10)[0]["selection"] == "Excluded"
    db.ingest(toronto, [{**channel, "reason": "explicit_city_statement", "location_match": "City stated"}])
    db.keywords([seattle])
    entries = db.pending_channels(10)
    assert entries[0]["selection"] == "Excluded"
    assert [match["criteria"]["city"] for match in entries[0]["matches"]] == ["Seattle"]
    db.keywords([])
    historical = db.pending_channels(10)[0]
    assert historical["selection"] == "Excluded"
    assert historical["matches"] == []
    assert lead_row(historical)[3] == toronto["niche"]


@pytest.mark.postgres
def test_full_workflow_requires_matching_approval_and_keeps_uncertainty(postgres):
    db, _ = postgres
    sheet = SheetFixture()
    with db.job("discover") as report:
        run_discovery(db, sheet, YouTubeFixture(), False, 10, report)
    gateway = SimpleNamespace(
        provider="fixture", model="stub",
        draft=lambda *args: DraftOutput(
            status="draft", subject="An editing sample", body="Would an editing sample help your interview series?",
            evidence_ids=["source-1"],
        ).model_dump_json(),
    )
    with db.job("draft") as report:
        run_drafting(db, gateway, None, "Podcast audio editing", set(), 10, report)
    assert report["drafts_created"] == 1
    sync_sheets(db, sheet, 10, {})
    displayed = dict(zip(LEAD_HEADERS, sheet.tabs["Leads"][1]))
    assert displayed["Contact Email"] == "booking@example.com"
    assert displayed["Outreach Status"] == "Pending Approval"
    db.enable_sender(True)
    requests = []

    def timeout(*args):
        requests.append(args)
        raise ApiError("gmail", "network_error", True)

    fake_gmail = SimpleNamespace(token=SimpleNamespace(headers=lambda: {}), submit=timeout)
    run_sender(db, sheet, fake_gmail, True, 5, 7, {})
    assert requests == []
    sheet.approvals.append([displayed["Draft ID"], displayed["Review Token"], "Approve", "Synthetic opt-in"])
    original_subject = sheet.tabs["Leads"][1][18]
    sheet.tabs["Leads"][1][18] = "Unexpected edit after approval"
    run_sender(db, sheet, fake_gmail, True, 5, 7, {})
    assert requests == []
    sheet.tabs["Leads"][1][18] = original_subject
    run_sender(db, sheet, fake_gmail, False, 5, 7, {})
    assert requests == []
    run_sender(db, sheet, fake_gmail, True, 5, 7, {})
    run_sender(db, sheet, fake_gmail, True, 5, 7, {})
    sync_sheets(db, sheet, 10, {})
    assert len(requests) == 1
    assert requests[0][0]["subject"] == original_subject
    assert sheet.tabs["Leads"][1][17].startswith("Needs Review")


def prepare_approved_leads(db, count):
    keyword = {"id": "keyword", "niche": "Business", "query": "Podcast", "mode": "channel", "target_format": ""}
    db.keywords([keyword])
    channels = ["UC" + char * 22 for char in "ABC"[:count]]
    db.ingest(keyword, [lead(channel) for channel in channels])
    for number, channel in enumerate(channels):
        add_draft(db, channel, f"test{number}@example.com", str(number))
    sheet = SheetFixture()
    sync_sheets(db, sheet, 10, {})
    sheet.approvals = [[displayed["Draft ID"], displayed["Review Token"], "Approve", "Synthetic opt-in"]
                       for row in sheet.tabs["Leads"][1:] if (displayed := dict(zip(LEAD_HEADERS, row)))]
    db.enable_sender(True)
    return sheet


@pytest.mark.postgres
def test_sender_queues_remaining_approvals_after_run_cap_and_daily_cap(postgres):
    db, _ = postgres
    sheet = prepare_approved_leads(db, 3)
    calls = []
    gmail = SimpleNamespace(token=SimpleNamespace(headers=lambda: {}), submit=lambda *args: calls.append(args) or "accepted")
    first = {}
    run_sender(db, sheet, gmail, True, 2, 7, first, run_cap=1)
    assert first["accepted"] == 1 and first["next_check"] == 2
    sync_sheets(db, sheet, 10, {})
    assert sum("next scheduled check" in row[17] for row in sheet.tabs["Leads"][1:]) == 2
    second = {}
    run_sender(db, sheet, gmail, True, 2, 7, second, run_cap=1)
    assert second["accepted"] == 1 and second["daily_cap"] == 1
    run_sender(db, sheet, gmail, True, 2, 7, {}, run_cap=1)
    assert len(calls) == 2
    sync_sheets(db, sheet, 10, {})
    assert any("nightly limit reached" in row[17] for row in sheet.tabs["Leads"][1:])


@pytest.mark.postgres
def test_explicit_gmail_throttle_retries_in_a_later_night(postgres):
    db, _ = postgres
    sheet = prepare_approved_leads(db, 1)
    calls = []
    def submit(draft, message_id, headers):
        calls.append(message_id)
        if len(calls) == 1:
            raise ApiError("gmail", "rate_limited", True, 300, 429)
        return "accepted"

    gmail = SimpleNamespace(token=SimpleNamespace(headers=lambda: {}), submit=submit)
    report = {}
    run_sender(db, sheet, gmail, True, 25, 7, report, run_cap=5)
    assert report["retry_queued"] == 1
    sync_sheets(db, sheet, 10, {})
    assert sheet.tabs["Leads"][1][17] == "Retry queued — Gmail rate limit"
    run_sender(db, sheet, gmail, True, 25, 7, {}, run_cap=5)
    assert len(calls) == 1

    db.execute("UPDATE send_attempts SET claimed_at=now()-interval '1 day',retry_at=now()-interval '1 second'")
    run_sender(db, sheet, gmail, True, 25, 7, {}, run_cap=5)
    run_sender(db, sheet, gmail, True, 25, 7, {}, run_cap=5)
    assert len(calls) == 2 and calls[0] == calls[1]
    row = db.execute("SELECT status,attempt_count FROM send_attempts").fetchone()
    assert row == {"status": "Gmail Accepted", "attempt_count": 2}


@pytest.mark.postgres
def test_manual_email_readies_draft_and_changed_address_blocks_approval(postgres):
    db, _ = postgres
    sheet = SheetFixture()
    with db.job("discover") as report:
        run_discovery(db, sheet, YouTubeFixture(), False, 10, report)
    sync_sheets(db, sheet, 10, {})
    channel = sheet.tabs["Leads"][1][0]
    read = sheet.rows
    entries = [[channel, "Synthetic channel", " MANUAL@example.com "]]
    def rows(address, **kwargs):
        if "BI4" in address:
            return [MANUAL_EMAIL_HEADER, *entries]
        if "BK4" in address:
            return [[""] * 60 + MANUAL_EMAIL_HEADER]
        return read(address, **kwargs)
    sheet.rows = rows
    assert import_manual_emails(db, sheet) == 1
    assert import_manual_emails(db, sheet) == 0
    gateway = SimpleNamespace(provider="fixture", model="stub", draft=lambda *args, **kwargs: DraftOutput(
        status="abstain", subject="", body="", evidence_ids=[],
    ).model_dump_json())
    run_drafting(db, gateway, None, "Video editing", set(), 10, {}, sender_name="Abdullah")
    keyword = db.execute("SELECT * FROM keywords").fetchone()
    competing_lead = "UC" + "A" * 22
    db.ingest(keyword, [{**lead(competing_lead), "public_email": "public@example.com"}])
    assert db.pending_channels(1)[0]["id"] == channel
    sync_sheets(db, sheet, 1, {})
    visible = dict(zip(LEAD_HEADERS, sheet.tabs["Leads"][1]))
    assert visible["Contact Email"] == "manual@example.com"
    assert visible["Outreach Status"] == "Pending Approval"
    assert visible["Draft Body"].endswith("Abdullah")
    sheet.approvals = [[visible["Draft ID"], visible["Review Token"], "Yes, approved", "Synthetic opt-in"]]
    report = {}
    run_sender(db, sheet, None, False, 5, 7, report)
    assert report["eligible"] == 1

    # Re-entering the same recipient under a different contact source preserves the draft.
    db.execute("UPDATE channels SET contact_status='Verified public contact' WHERE id=%s",(channel,))
    assert import_manual_emails(db, sheet) == 1
    current = db.execute("SELECT draft_status FROM channels WHERE id=%s",(channel,)).fetchone()
    assert current["draft_status"] == "Pending Approval"
    assert str(db.latest_draft(channel)["id"]) == visible["Draft ID"]
    entries[0][-1] = "changed@example.com"
    report = {}
    run_sender(db, sheet, None, False, 5, 7, report)
    assert report["blocked"] == 1 and "eligible" not in report
    late_sync = {}
    sync_sheets(db, sheet, 1, late_sync)
    assert late_sync["manual_email_edits_synced"] == 1
    assert import_manual_emails(db, sheet) == 0
    run_drafting(db, gateway, None, "Video editing", set(), 10, {}, sender_name="Abdullah")
    latest = db.latest_draft(channel)
    assert latest["recipient"] == "changed@example.com"
    assert str(latest["id"]) != visible["Draft ID"]



@pytest.mark.postgres
def test_preparation_cycle_drafts_ready_contacts_beyond_research_limit(postgres):
    db, _ = postgres
    keyword = {"id": "keyword", "niche": "Business", "query": "podcast", "mode": "channel", "target_format": ""}
    db.keywords([keyword])
    manual_one, manual_two, public, no_contact, archived = ("UC" + char * 22 for char in "ABCDE")
    db.ingest(keyword, [
        lead(manual_one), lead(manual_two),
        {**lead(public), "public_email": "public@example.com",
         "metadata": {"title": "Synthetic channel", "subscribers": 2000,
                      "description": "We interview independent financial planners about retirement planning.\n"
                                     "For business inquiries: public@example.com"}},
        lead(no_contact), lead(archived),
    ])
    db.set_manual_emails({
        manual_one: "manual1@example.com", manual_two: "manual2@example.com", archived: "archived@example.com",
    })
    db.set_lead_actions({archived: "No reply"})
    model = SimpleNamespace(
        provider="fixture", model="stub",
        draft=lambda *args, **kwargs: DraftOutput(
            status="draft", subject="An editing sample", body="Would an editing sample help your interview series?",
            evidence_ids=["source-1"],
        ).model_dump_json(),
    )
    report = {}
    run_drafting(db, model, None, "Video editing", set(), 1, report, cycle_deadline=time.monotonic() + 60)
    assert report["contact_ready_in_queue"] == 3
    assert report["manual_drafts_created"] == 2
    assert report["public_drafts_created"] == 1
    assert report["drafts_created"] == 3

    sheet = SheetFixture()
    sync_report = {}
    sync_sheets(db, sheet, 10, sync_report)
    shown = {row[0]: dict(zip(LEAD_HEADERS, row)) for row in sheet.tabs["Leads"][1:]}
    assert sync_report["new_leads_published"] == 4
    assert set(shown) == {manual_one, manual_two, public, no_contact}
    assert all(shown[channel]["Outreach Status"] == "Pending Approval"
               for channel in (manual_one, manual_two, public))
    assert not shown[no_contact]["Draft ID"]


@pytest.mark.postgres
def test_public_email_priority_and_qualified_only_without_contact(postgres):
    db, _ = postgres
    sheet = SheetFixture()
    keyword = {"id": "keyword", "niche": "Business", "query": "podcast", "mode": "channel", "target_format": ""}
    db.keywords([keyword])
    qualified, review, with_email, with_email_review = ("UC" + ch * 22 for ch in "ABYZ")
    db.ingest(keyword, [
        {**lead(qualified), "public_email": None},
        {**lead(review), "selection": "Needs Review", "public_email": None},
        {**lead(with_email), "public_email": "business@example.com"},
        {**lead(with_email_review), "selection": "Needs Review", "public_email": "booking@example.com"},
    ])
    assert db.drafting_queue(1)[0]["id"] == with_email
    sync_sheets(db, sheet, 2, {})
    assert [row[0] for row in sheet.tabs["Leads"][1:]] == [with_email, with_email_review]
    sync_sheets(db, sheet, 10, {})
    assert [row[0] for row in sheet.tabs["Leads"][1:]] == [with_email, with_email_review, qualified]

    db.ingest(keyword, [{**lead(with_email), "public_email": None}])
    sync_sheets(db, sheet, 10, {})
    visible = dict(zip(LEAD_HEADERS, sheet.tabs["Leads"][1]))
    assert visible["Contact Email"] == "" and visible["Priority"] == "Standard"



@pytest.mark.postgres
def test_new_sheet_leads_publish_before_an_existing_public_contact_refresh(postgres):
    db, _ = postgres
    sheet = SheetFixture()
    keyword = {"id": "keyword", "niche": "Business", "query": "podcast", "mode": "channel", "target_format": ""}
    db.keywords([keyword])
    existing, new, excluded = ("UC" + char * 22 for char in "ABC")
    old_lead = {**lead(existing), "public_email": "public@example.com"}
    db.ingest(keyword, [old_lead])
    sync_sheets(db, sheet, 1, {})
    db.ingest(keyword, [
        old_lead, lead(new), {**lead(excluded), "selection": "Excluded", "reason": "fixture_exclusion"},
    ])

    report = {}
    sync_sheets(db, sheet, 1, report)
    assert [row[0] for row in sheet.tabs["Leads"][1:]] == [existing, new]
    assert report["new_leads_published"] == 1
    assert report["existing_leads_updated"] == 0

    # A qualifying channel can be missing even after a previous successful sync.
    sheet.tabs["Leads"].pop()
    sync_sheets(db, sheet, 1, {})
    assert [row[0] for row in sheet.tabs["Leads"][1:]] == [existing, new]


@pytest.mark.postgres
def test_rolling_discovery_checks_one_due_keyword_per_run(postgres):
    db, _ = postgres
    sheet = SheetFixture()
    sheet.tabs["Keywords"] = [
        ["Niche", "Keyword", "Enabled", "Search Mode"],
        ["Finance", "Podcast", True, "Video"],
        ["Property", "Interviews", True, "Channel"],
    ]
    calls = []

    class RollingYouTube(YouTubeFixture):
        def search(self, keyword, pages):
            calls.append((keyword["query"], pages, keyword["recent_first"]))
            return {"UC" + "C" * 22: None}, 1

    stamp = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(minute=20)
    run_discovery(db, sheet, RollingYouTube(), False, 10, {}, rolling=True, now=stamp)
    assert len(calls) == 1
    run_discovery(db, sheet, RollingYouTube(), False, 10, {}, rolling=True, now=stamp)
    assert set(calls) == {("Podcast", 1, True), ("Interviews", 1, False)}
    assert len(calls) == 2

    db.execute("UPDATE keywords SET next_run_at=now()")
    bonus = stamp.replace(hour=stamp.hour - stamp.hour % 2, minute=0)
    run_discovery(db, sheet, RollingYouTube(), False, 10, {}, rolling=True, now=bonus)
    assert len(calls) == 4



@pytest.mark.postgres
def test_discovery_adds_public_email_from_consistent_video_descriptions(postgres):
    db, _ = postgres
    sheet = SheetFixture()

    class VideoEvidence(YouTubeFixture):
        def channels(self, ids):
            channel = super().channels(ids)[0]
            channel["snippet"]["description"] = "We discuss savings and investing with independent experts."
            channel["contentDetails"] = {"relatedPlaylists": {"uploads": "fixture"}}
            return [channel]

        def uploads(self, playlist, *, page_limit):
            assert playlist == "fixture" and page_limit == 1
            return [], True, ["Retirement planning for freelancers"], ["latest", "older"]

        def public_video_descriptions(self, video_ids):
            assert video_ids == ["latest", "older"]
            return {video: {"channelId": "UC" + "C" * 22,
                            "description": "For business inquiries: public@example.com"} for video in video_ids}

    report = {}
    run_discovery(db, sheet, VideoEvidence(), False, 10, report)
    assert report["new_public_contacts"] == report["new_leads"] == 1
    sync_sheets(db, sheet, 10, {})
    row = dict(zip(LEAD_HEADERS, sheet.tabs["Leads"][1]))
    assert row["Contact Email"] == "public@example.com"
    assert row["Contact Source URL"] == "https://www.youtube.com/watch?v=latest"
    assert row["Priority"] == "High"

@pytest.mark.postgres
def test_new_sheet_rows_require_recent_publication_evidence(postgres):
    db, _ = postgres
    keyword = {
        "id": "activity-test", "niche": "Business", "query": "podcast",
        "mode": "channel", "target_format": "",
    }
    db.keywords([keyword])
    now = datetime.now(timezone.utc)
    recent, stale, unknown = (lead("UC" + letter * 22) for letter in "ABC")
    recent["metadata"]["publications"] = [(now - timedelta(days=89)).isoformat()]
    stale["metadata"]["publications"] = [(now - timedelta(days=91)).isoformat()]
    db.ingest(keyword, [recent, stale, unknown])

    candidates = db.pending_channels(10, sheet_ids=[], require_recent_upload=True)
    assert [candidate["id"] for candidate in candidates] == [recent["id"]]


@pytest.mark.postgres
def test_manual_draft_job_preserves_review_and_cannot_publish_new_leads(postgres):
    db, _ = postgres
    keyword = {"id": "manual-split", "niche": "Business", "query": "podcast",
               "mode": "channel", "target_format": ""}
    db.keywords([keyword])
    manual, public, pending = ("UC" + letter * 22 for letter in "ABC")
    db.ingest(keyword, [lead(manual), lead(public), lead(pending)])
    db.set_manual_emails({manual: "manual@example.com", pending: "pending@example.com"})
    db.execute("UPDATE channels SET draft_status='Pending Approval' WHERE id=%s",(pending,))

    assert {row["id"] for row in db.drafting_queue(10, scope="manual")} == {manual}
    assert {row["id"] for row in db.drafting_queue(10, scope="public")} == {public}
    existing = db.pending_channels(10, sheet_ids=[manual], existing_only=True)
    assert {row["id"] for row in existing} == {manual}


@pytest.mark.postgres
def test_published_leads_can_be_drafted_and_sent_after_discovery_exclusion(postgres):
    db, _ = postgres
    keyword = {"id": "older", "niche": "Business", "query": "podcast",
               "mode": "channel", "target_format": ""}
    db.keywords([keyword])
    published, unpublished, public = ("UC" + letter * 22 for letter in "ABC")
    db.ingest(keyword, [lead(published), lead(unpublished),
                        {**lead(public), "public_email": "public@example.com"}])
    db.acknowledge_channels(db.pending_channels(10, sheet_ids=[published, public], existing_only=True))
    db.set_manual_emails({published: "fixture@example.com", unpublished: "other@example.com"})
    db.execute("UPDATE channel_matches SET selection='Excluded'")
    db.keywords([])

    candidates = db.drafting_queue(10, scope="manual")
    assert [(row["id"], row["selection"]) for row in candidates] == [(published, "Excluded")]
    assert {row["id"] for row in db.drafting_queue(10, scope="existing")} == {published, public}
    draft = add_draft(db, published, "fixture@example.com", "historical-match")
    latest = db.latest_draft(published)
    assert db.eligible(draft, 7) is None
    db.import_approvals({draft: {"token": latest["review_token"], "evidence": "Synthetic opt-in"}})
    assert db.eligible(draft, 7)["id"] == draft
    assert {row["id"] for row in db.drafting_queue(10, scope="existing")} == {public}
    db.set_lead_actions({published: "Other"})
    assert db.eligible(draft, 7) is None
    db.set_lead_actions({public: "No email"})
    assert not db.drafting_queue(10, scope="existing")


@pytest.mark.postgres
def test_pasted_lead_reaches_outreach_and_only_sends_after_current_approval(postgres):
    db, _ = postgres
    channel = "UC" + "M" * 22
    lookup = []
    now = datetime.now(timezone.utc)
    dates = [(now - timedelta(days=7 * week)).isoformat() for week in range(3)]

    class PasteSheet(SheetFixture):
        inputs = ["Synthetic Studio", "person@example.com", "Travel", "@synthetic"]
        receipts = []
        inline = None
        source = None

        def metadata(self):
            return {"sheets": [{"properties": {"title": "Leads", "sheetId": 1}}]}

        def has_protected_bindings(self, _):
            return True

        def rows(self, address, **kwargs):
            if "CV1004" in address:
                return [INTAKE_HEADERS]
            if "CV1005" in address:
                return [self.inputs + (self.receipts if "DA2000" in address else [])]
            if address == "'Leads'!A4:BK4":
                return [[""] * 26 + ["Lead action"]]
            if address == "'Leads'!AL4":
                return [["Approval"]]
            if address == "'Leads'!AA5:AK":
                return [["Active", "", "", "", channel, "", "", "", "", "", INLINE_EMAIL_FORMULA]] if self.inline else []
            if address == "'Leads'!AE5:AK5":
                return [[channel]] if self.inline else []
            if address == "'Leads'!AE5:AE5":
                return [[channel]] if self.inline else []
            if address == "'Leads'!AK5":
                return [["person@example.com"]]
            return super().rows(address, **kwargs)

        def put(self, address, values):
            if "CZ1005" in address:
                self.receipts = values[0]
            elif "CU2" in address:
                self.source = values[0][0]
            else:
                super().put(address, values)

        def batch_update(self, requests):
            for request in requests:
                item = request["updateCells"]
                if item["start"]["columnIndex"] == 26:
                    self.inline = item["rows"][0]["values"]
                    assert self.inline[11]["userEnteredValue"] == {"stringValue": "Not approved"}

    class IntakeYouTube:
        def get(self, endpoint, **filters):
            assert endpoint == "channels" and filters["forHandle"] == "@synthetic"
            lookup.append(endpoint)
            return {"items": [{"id": channel, "snippet": {"title": "Synthetic Studio"},
                              "contentDetails": {"relatedPlaylists": {"uploads": "uploads"}}}]}

        def uploads(self, *_args, **_kwargs):
            return dates, True, ["Running the Alpine Loop"], ["example1234"]

        def public_video_descriptions(self, _):
            return {"example1234": {"channelId": channel, "title": "Running the Alpine Loop",
                                    "description": "A weekend trip between trail huts.", "duration": "PT15M"}}

    sheet, youtube = PasteSheet(), IntakeYouTube()
    report = {}
    import_pasted_leads(db, sheet, youtube, report)
    assert report == {"paste_area_checked": True, "pasted_leads_registered": 1}
    assert sheet.receipts[0] == REGISTERED
    sheet.receipts = []  # Recover after registration succeeded and the first sheet write was lost.
    import_pasted_leads(db, sheet, youtube, {})
    assert lookup == ["channels"]
    assert not db.pending_channels(10, sheet_ids=[], existing_only=True)

    model = SimpleNamespace(provider="fixture", model="fixture", draft=lambda *_args, **_kwargs:
                            '{"status":"abstain","subject":"","body":"","evidence_ids":[]}')
    run_drafting(db, model, None, "Video editing", set(), 10, {}, sender_name="Abdullah",
                 personalized=True, scope="existing")
    sync_sheets(db, sheet, 10, {}, existing_only=True, publish_manual_intake=True)
    visible = dict(zip(LEAD_HEADERS, sheet.tabs["Leads"][1]))
    assert sheet.source == channel
    assert visible["Niches"] == "Travel"
    assert visible["Outreach Status"] == "Pending Approval"
    assert "Running the Alpine Loop" in visible["Draft Body"]

    # This workbook is a fixture and Gmail is an in-memory recorder.
    attempts = []
    gmail = SimpleNamespace(token=SimpleNamespace(headers=dict),
                            submit=lambda draft, *_: attempts.append(draft["recipient"]) or "fixture")
    db.enable_sender(True)
    run_sender(db, sheet, gmail, True, 5, 7, {}, window_open=lambda: True)
    assert attempts == []
    sheet.approvals = [[visible["Draft ID"], visible["Review Token"], "Yes, approved", "Synthetic opt-in"]]
    run_sender(db, sheet, gmail, True, 5, 7, {}, window_open=lambda: True)
    assert attempts == ["person@example.com"]
    run_sender(db, sheet, gmail, True, 5, 7, {}, window_open=lambda: True)
    assert attempts == ["person@example.com"]


def test_pasted_name_requires_an_unambiguous_channel_match():
    matches = [{"id": "UC" + letter * 22, "snippet": {"title": "Studio", "description": "Travel films"}}
               for letter in "AB"]
    youtube = SimpleNamespace(get=lambda endpoint, **_: {
        "items": [{"id": {"channelId": item["id"]}} for item in matches]
        if endpoint == "search" else matches
    })
    with pytest.raises(ValueError, match="Paste the channel link"):
        resolve_channel(youtube, "Studio", "", "studio@example.com", "Travel")
    matches.pop()
    assert resolve_channel(youtube, "Studio", "", "studio@example.com", "Travel") == matches[0]


@pytest.mark.postgres
def test_discovery_sync_leaves_pasted_row_for_hourly_job(postgres):
    db, _ = postgres
    manual = "UC" + "M" * 22
    auto = "UC" + "V" * 22
    email = "manual@example.com"
    now = datetime.now(timezone.utc)

    class MainLeadsSheet(SheetFixture):
        def __init__(self):
            super().__init__()
            self.grid = {
                5: {27: {"userEnteredValue": {"stringValue": "Travel"}},
                    28: {"userEnteredValue": {"stringValue": "Pasted studio"}},
                    29: {"userEnteredValue": {"stringValue": "@pastedstudio"}},
                    36: {"userEnteredValue": {"stringValue": email}}}
            }

        def metadata(self):
            return {"sheets": [{"properties": {"title": "Leads", "sheetId": 1}}]}

        def has_protected_bindings(self, _):
            return True

        def rows(self, address, **kwargs):
            if address == "'Leads'!A4:BK4":
                return [[""] * 26 + ["Lead action"]]
            if address == "'Leads'!AA4:AK4":
                return [INLINE_INPUT_HEADER]
            if address == "'Leads'!AL4":
                return [["Approval"]]
            if "CV1004" in address:
                return [INTAKE_HEADERS]
            if "CV1005" in address:
                return []
            match = re.fullmatch(r"'Leads'!([A-Z]+)([0-9]+)(?::([A-Z]+)([0-9]*))?", address)
            if match:
                first_col, first_row, last_col, last_row = match.groups()

                def col_idx(name):
                    number = 0
                    for char in name:
                        number = number * 26 + ord(char) - 64
                    return number - 1

                start = col_idx(first_col)
                if start >= 26:
                    end = col_idx(last_col or first_col)
                    stop = int(last_row or max(self.grid)) if last_col else int(first_row)
                    result = []
                    for row in range(int(first_row), stop + 1):
                        entries = self.grid.get(row, {})
                        values = [next(iter(entries.get(column, {}).get("userEnteredValue", {}).values()), "")
                                  for column in range(start, end + 1)]
                        while values and values[-1] == "":
                            values.pop()
                        result.append(values)
                    while result and not result[-1]:
                        result.pop()
                    return result
            return super().rows(address, **kwargs)

        def put(self, address, values):
            if "CU" in address or "BI" in address:
                return
            super().put(address, values)

        def inline_approval_cells(self, *, include_binding=False):
            cols = list(range(30, 38)) + ([96] if include_binding else [])
            return [[self.grid.get(row, {}).get(col, {}) for col in cols] for row in range(5, max(self.grid) + 1)]

        def batch_update(self, requests):
            for request in requests:
                update = request["updateCells"]
                row = update["start"]["rowIndex"] + 1
                col = update["start"]["columnIndex"]
                for offset, entry in enumerate(update["rows"], row):
                    if col == 0:
                        values = [next(iter(cell.get("userEnteredValue", {}).values()), "") for cell in entry["values"]]
                        self.tabs["Leads"][offset - 1] = values
                    else:
                        self.grid.setdefault(offset, {}).update(enumerate(entry["values"], start=col))

    class YouTube:
        def get(self, endpoint, **filters):
            assert endpoint == "channels" and filters["forHandle"] == "@pastedstudio"
            return {"items": [{"id": manual, "snippet": {"title": "Pasted studio"},
                              "contentDetails": {"relatedPlaylists": {"uploads": "uploads"}}}]}

        def uploads(self, *_args, **_kwargs):
            return [now.isoformat()], True, ["Alpine Weekend Trek"], ["example1234"]

        def public_video_descriptions(self, _):
            return {"example1234": {"channelId": manual, "title": "Alpine Weekend Trek", "duration": "PT15M"}}

    sheet = MainLeadsSheet()
    keyword = {"id": "concurrent", "niche": "Travel", "query": "Hiking", "mode": "channel", "target_format": ""}
    db.keywords([keyword])
    db.ingest(keyword, [lead(auto), {**lead(manual), "selection": "Excluded"}])
    sync_sheets(db, sheet, 10, {})
    assert sheet.rows("'Leads'!AE6") == [[auto]]
    assert sheet.rows("'Leads'!AC5:AD5") == [["Pasted studio", "@pastedstudio"]]
    assert sheet.rows("'Leads'!AK5") == [[email]]
    assert not sheet.rows("'Leads'!AE5")

    report = {}
    import_pasted_leads(db, sheet, YouTube(), report, bind=lambda *args: bind_pasted_lead(db, sheet, *args))
    assert report["pasted_leads_registered"] == 1
    assert sheet.rows("'Leads'!AE5") == [[manual]]
    assert sheet.rows("'Leads'!AK5") == [[email]]
    assert sheet.rows("'Leads'!AL5") == [["Not approved"]]

    model = SimpleNamespace(provider="fixture", model="fixture", draft=lambda *_args, **_kwargs:
                            '{"status":"abstain","subject":"","body":"","evidence_ids":[]}')
    run_drafting(db, model, None, "Video editing", set(), 10, {}, sender_name="Abdullah",
                 personalized=True, scope="existing")
    sync_sheets(db, sheet, 10, {}, existing_only=True, publish_manual_intake=True)
    rows = {row[0]: dict(zip(LEAD_HEADERS, row)) for row in sheet.tabs["Leads"][1:]}
    assert rows[manual]["Outreach Status"] == "Pending Approval"
    assert "Alpine Weekend Trek" in rows[manual]["Draft Body"]
    assert not rows[auto]["Draft ID"]
    assert sheet.rows("'Leads'!AE5:AE6") == [[manual], [auto]]
    assert db.eligible(db.latest_draft(manual)["id"], 7) is None
