"""Run discovery, drafting, sync, or delivery with the existing job controls and budgets."""

import json
import time

from ..config import ConfigError
from ..domain import normalize_email
from ..integrations import ApiError, Gmail, GoogleToken, YouTube
from ..manual_intake import import_pasted_leads
from ..operator_settings import draft_profile, read_settings
from ..outreach import outreach_window_open, run_sender
from ..sheets_sync import bind_pasted_lead, import_manual_emails, sync_sheets
from ..workflows import run_discovery, run_drafting
from .clients import model_clients, sheets_client


def scheduled(args, db, settings, client):
    command = args.command
    limit = settings.integer("CHANNELSCOUT_BATCH_LIMIT", 10, 1, 100)
    if command == "discover":
        sheets = sheets_client(settings, client)
        if read_settings(sheets).get("Run discovery") == "No":
            print("Discovery paused in Settings.")
            return 0
        quotas = {
            "search": settings.integer("YOUTUBE_SEARCH_BUDGET", 90, 1, 10000),
            "general": settings.integer("YOUTUBE_GENERAL_BUDGET", 9000, 1, 1000000),
        }
        deadline = time.monotonic() + 540

        def reserve(bucket):
            if time.monotonic() > deadline:
                raise ApiError("youtube", "job_deadline")
            db.reserve(bucket, quotas[bucket])

        youtube = YouTube(client, settings.require("YOUTUBE_API_KEY"), reserve)
        with db.job(command) as report:
            run_discovery(
                db,
                sheets,
                youtube,
                True,
                limit,
                report,
                rolling=args.rolling,
            )
    elif command == "draft":
        sheets = sheets_client(settings, client)
        controls = read_settings(sheets)
        if controls.get("Prepare outreach drafts") == "No":
            print("Drafting paused in Settings.")
            return 0
        offer, sender_name = draft_profile(controls, settings)
        primary, fallback = model_clients(settings, client)
        hosts = {
            host.strip().lower()
            for host in settings.get("CHANNELSCOUT_CONTACT_DOMAINS").split(",")
            if host.strip()
        }
        with db.job(command) as report:
            report["draft_scope"] = args.scope
            deadline = time.monotonic() + 420 if args.prepare_cycle else None
            if args.scope != "public":
                report["manual_emails_changed"] = import_manual_emails(db, sheets)
            youtube = None
            if args.scope in {"manual", "existing"} and settings.get("YOUTUBE_API_KEY"):
                budgets = {
                    "search": settings.integer("YOUTUBE_SEARCH_BUDGET", 90, 1, 10000),
                    "general": settings.integer(
                        "YOUTUBE_GENERAL_BUDGET", 9000, 1, 1000000
                    ),
                }
                youtube = YouTube(
                    client,
                    settings.require("YOUTUBE_API_KEY"),
                    lambda bucket: db.reserve(bucket, budgets[bucket]),
                )
            if args.intake and args.scope == "existing" and youtube:
                try:
                    import_pasted_leads(
                        db,
                        sheets,
                        youtube,
                        report,
                        deadline=min(deadline or float("inf"), time.monotonic() + 90),
                        bind=lambda *args: bind_pasted_lead(db, sheets, *args),
                    )
                except ApiError as error:
                    report["intake_error"] = error.code
                    report["errors"] = report.get("errors", 0) + 1
            run_drafting(
                db,
                primary,
                fallback,
                offer,
                hosts,
                limit,
                report,
                refresh=args.refresh,
                sender_name=sender_name,
                personalized=True,
                scope=args.scope,
                youtube=youtube,
                cycle_deadline=deadline,
            )
    elif command == "sync-sheets":
        sheet_limit = settings.integer("CHANNELSCOUT_SHEET_BATCH_LIMIT", 200, 1, 500)
        sheets = sheets_client(settings, client)
        deadline = time.monotonic() + 120
        with db.job(command) as report:
            while (
                sync_sheets(
                    db,
                    sheets,
                    sheet_limit,
                    report,
                    require_recent_upload=True,
                    existing_only=args.existing_only,
                    publish_manual_intake=args.publish_intake,
                )
                == sheet_limit
                and args.drain
            ):
                if time.monotonic() >= deadline:
                    report["sheet_sync_budget_reached"] = True
                    report["deferred"] = report.get("deferred", 0) + 1
                    break
    else:
        dry_run = settings.flag("OUTREACH_DRY_RUN", True)
        if args.scheduled and (
            dry_run
            or db.execute(
                "SELECT paused FROM sender_control WHERE singleton"
            ).fetchone()["paused"]
        ):
            print("Scheduled sending paused.")
            return 0
        live = args.live or args.scheduled
        if live and dry_run:
            raise ConfigError("Live sending is disabled by OUTREACH_DRY_RUN")
        sheets = sheets_client(settings, client)
        gmail = None
        if live:
            admin = db.execute(
                "SELECT rolsuper FROM pg_roles WHERE rolname=current_user"
            ).fetchone()["rolsuper"]
            if admin:
                raise ConfigError("Live sending requires a restricted PostgreSQL role")
            gmail = Gmail(
                client,
                GoogleToken.gmail(settings),
                normalize_email(settings.require("GMAIL_SENDER_EMAIL")),
            )
        cap = settings.integer("OUTREACH_DAILY_CAP", 5, 1, 25)
        days = settings.integer("OUTREACH_APPROVAL_DAYS", 7, 1, 30)
        run_cap = settings.integer("OUTREACH_PER_RUN_CAP", min(5, cap), 1, cap)
        with db.job(command) as report:
            run_sender(
                db,
                sheets,
                gmail,
                live,
                cap,
                days,
                report,
                window_open=outreach_window_open,
                run_cap=run_cap,
            )
        status_changes = (
            "accepted",
            "rejected",
            "retry_queued",
            "uncertain",
            "stale_claims",
            "delivery_status_updates",
            "approval_holds_cleared",
        )
        if live and any(report.get(metric) for metric in status_changes):
            try:
                with db.job("sync-sheets") as sync_report:
                    sheet_limit = settings.integer(
                        "CHANNELSCOUT_SHEET_BATCH_LIMIT", 200, 1, 500
                    )
                    sync_sheets(
                        db,
                        sheets,
                        sheet_limit,
                        sync_report,
                        require_recent_upload=True,
                        existing_only=True,
                    )
            except ApiError as error:
                if error.code != "job_already_running":
                    raise
    counts = {key: value for key, value in report.items() if key != "keywords"}
    print(json.dumps(counts, ensure_ascii=False))
    return 1 if report.get("errors") or report.get("uncertain") else 0
