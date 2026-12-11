import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg

from .config import ConfigError, Settings
from .db import Database
from .domain import (
    CHANNEL_ID,
    OUTREACH_WINDOW_LABEL,
    fingerprint,
    normalize_email,
    validate_draft,
)
from .integrations import ApiError, Gmail, GoogleToken, Model, Sheets, YouTube
from .manual_intake import import_pasted_leads
from .operator_settings import draft_profile, read_settings, setup_settings
from .outreach import export_review_csv, outreach_window_open, run_sender
from .sheets_sync import bind_pasted_lead, import_manual_emails, sync_sheets
from .workflows import channel_evidence, run_discovery, run_drafting


def parser():
    parser = argparse.ArgumentParser(prog="channel-scout")
    parser.add_argument("--project-dir", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="command", required=True)
    for name in (
        "migrate",
        "doctor",
        "setup-sheets",
        "sender-pause",
        "sender-enable",
        "send-status",
        "job-status",
    ):
        commands.add_parser(name)
    discover = commands.add_parser("discover")
    discover.add_argument(
        "--rolling",
        action="store_true",
        help="Search one page per keyword with a second niche in selected quota slots",
    )
    draft = commands.add_parser("draft")
    draft.add_argument(
        "--refresh",
        action="store_true",
        help="Recheck current pending drafts in addition to due leads",
    )
    draft.add_argument(
        "--prepare-cycle",
        action="store_true",
        help="Process ready email contacts before the limited research batch",
    )
    draft.add_argument(
        "--scope",
        choices=("all", "public", "manual", "existing"),
        default="all",
        help="Limit drafting to public, manual, or published leads with an email",
    )
    draft.add_argument(
        "--intake", action="store_true", help="Check Leads for pasted channels"
    )
    sheet_sync = commands.add_parser("sync-sheets")
    sheet_sync.add_argument(
        "--existing-only",
        action="store_true",
        help="Update existing Leads only without publishing new channels",
    )
    sheet_sync.add_argument(
        "--publish-intake", action="store_true", help="Publish leads pasted by Abdullah"
    )
    sheet_sync.add_argument(
        "--drain",
        action="store_true",
        help="Publish additional batches within the scheduled cycle",
    )
    export = commands.add_parser("export-outreach")
    export.add_argument("csv_path", type=Path)
    send = commands.add_parser("send-approved")
    send_mode = send.add_mutually_exclusive_group()
    send_mode.add_argument("--live", action="store_true")
    send_mode.add_argument(
        "--scheduled",
        action="store_true",
        help="Send only when live delivery is enabled",
    )
    suppress = commands.add_parser("suppress")
    suppress.add_argument("recipient")
    label = commands.add_parser("label-format")
    label.add_argument("channel_id")
    label.add_argument("--content", default="")
    label.add_argument("--upload", default="")
    label.add_argument("--evidence", required=True)
    revise = commands.add_parser("revise-draft")
    revise.add_argument("channel_id")
    revise.add_argument("reviewed_json", type=Path)
    resolve = commands.add_parser("resolve-send")
    resolve.add_argument("draft_id", type=UUID)
    result = resolve.add_mutually_exclusive_group(required=True)
    result.add_argument("--gmail-id")
    result.add_argument("--confirmed-not-sent", action="store_true")
    return parser


def sheets_client(settings, client):
    return Sheets(
        client,
        settings.require("GOOGLE_SHEETS_ID"),
        GoogleToken.sheets(settings),
        approval_editor=settings.get("GMAIL_SENDER_EMAIL").strip().lower() or None,
    )


def model_clients(settings, client):
    provider = settings.get("MODEL_PROVIDER", "groq").lower()
    if provider not in {"groq", "ollama"}:
        raise ConfigError("MODEL_PROVIDER must be groq or ollama")
    default_name = "openai/gpt-oss-20b" if provider == "groq" else "qwen3.5:4b"
    local_url = settings.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    if provider == "ollama" or settings.flag("OLLAMA_FALLBACK_ENABLED"):
        url = httpx.URL(local_url)
        if (
            url.scheme != "http"
            or url.host not in {"localhost", "127.0.0.1", "::1"}
            or url.username
            or url.password
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
        ):
            raise ConfigError("OLLAMA_BASE_URL must use the local loopback address")
    primary = Model(
        client,
        provider,
        settings.get("MODEL_NAME", default_name),
        key=settings.require("GROQ_API_KEY") if provider == "groq" else "",
        local_url=local_url,
    )
    fallback = None
    if provider == "groq" and settings.flag("OLLAMA_FALLBACK_ENABLED"):
        fallback = Model(
            client,
            "ollama",
            settings.get("OLLAMA_FALLBACK_MODEL", "qwen3.5:4b"),
            local_url=local_url,
        )
    return primary, fallback


def doctor(db, settings):
    current = db.execute(
        """SELECT current_database() AS database,to_regclass('schema_migrations') IS NOT NULL AS migrated,
           (SELECT rolsuper FROM pg_roles WHERE rolname=current_user) AS admin"""
    ).fetchone()
    ready = {
        name: bool(settings.get(name))
        for name in (
            "YOUTUBE_API_KEY",
            "GROQ_API_KEY",
            "GOOGLE_SHEETS_ID",
            "GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON",
            "CHANNELSCOUT_OFFER",
            "GMAIL_OAUTH_REFRESH_TOKEN",
        )
    }
    current["paused"] = (
        db.execute("SELECT paused FROM sender_control WHERE singleton").fetchone()[
            "paused"
        ]
        if current["migrated"]
        else True
    )
    print(
        json.dumps(
            {
                **current,
                "credentials_configured": ready,
                "dry_run": settings.flag("OUTREACH_DRY_RUN", True),
            }
        )
    )


def revise_draft(db, channel_id, path):
    with db.conn.transaction():
        current = db.execute(
            """SELECT * FROM channels WHERE id=%s AND selection='Qualified'
               AND metadata_at>now()-interval '29 days' AND contact_status='Verified public contact' FOR UPDATE""",
            (channel_id,),
        ).fetchone()
        if not current or not current["contact_email"]:
            raise ConfigError(
                "The lead needs a current verified contact before revising the draft"
            )
        contact = current["metadata"].get("video_public_contact")
        evidence = channel_evidence(
            current["metadata"],
            include_titles=bool(
                contact and current["contact_source"] == contact["source"]
            ),
        )
        output = validate_draft(path.read_text(encoding="utf-8-sig"), evidence)
        if output.status != "draft":
            raise ConfigError("A revised draft must have draft status")
        key = (
            fingerprint(channel_id, current["contact_email"], evidence)
            + ":"
            + str(uuid4())
        )
        draft_id = db.save_draft(
            channel_id, current["contact_email"], output, key, "human", "reviewed"
        )
        db.draft_result(
            channel_id,
            current["contact_email"],
            current["contact_source"],
            current["contact_status"],
            "Pending Approval",
            max(current["draft_due"], datetime.now(timezone.utc)),
        )
    print(f"New draft version {draft_id} is pending approval.")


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


def main(argv=None):
    args = parser().parse_args(argv)
    # LangGraph state contains contact and draft data. Keep automatic tracing disabled.
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    settings = Settings(args.project_dir.resolve())
    command = args.command
    try:
        if (
            command == "send-approved"
            and (args.live or args.scheduled)
            and not outreach_window_open()
        ):
            print(f"Approved outreach waits for {OUTREACH_WINDOW_LABEL}.")
            return 0
        maintenance = command in {
            "migrate",
            "sender-enable",
            "sender-pause",
            "resolve-send",
        }
        with (
            Database(settings.postgres(maintenance=maintenance)) as db,
            httpx.Client(
                timeout=httpx.Timeout(12, connect=5),
                trust_env=False,
                follow_redirects=False,
                headers={
                    "User-Agent": "ChannelScout/0.1",
                    "Accept": "application/json",
                },
            ) as client,
        ):
            if command == "migrate":
                paths = list((settings.root / "migrations").glob("*.sql"))
                if not paths:
                    raise ConfigError("Migration folder is missing or empty")
                db.migrate(paths)
                print("ChannelScout schema is current.")
            elif command == "doctor":
                doctor(db, settings)
            elif command == "setup-sheets":
                sheets = sheets_client(settings, client)
                sheets.setup_headers()
                sheets.setup_priority_colors()
                setup_settings(sheets)
                print(
                    "ChannelScout Settings, Sheet headers and priority colors are current."
                )
            elif command == "export-outreach":
                count = export_review_csv(db, args.csv_path)
                print(f"Exported {count} drafts for review.")
            elif command in {"sender-enable", "sender-pause"}:
                if command == "sender-enable":
                    sheets_client(settings, client).verified_approvals()
                db.enable_sender(command == "sender-enable")
                print("Sender control updated.")
            elif command == "send-status":
                print(
                    json.dumps(
                        db.execute(
                            """SELECT draft_id,message_id,gmail_id,status,reason,claimed_at,finished_at
                       FROM send_attempts ORDER BY claimed_at DESC LIMIT 25"""
                        ).fetchall(),
                        default=str,
                    )
                )
            elif command == "job-status":
                print(
                    json.dumps(
                        db.execute(
                            """SELECT DISTINCT ON (job) job,status,started_at,finished_at,
                       report - 'keywords' AS counts FROM job_runs ORDER BY job,started_at DESC"""
                        ).fetchall(),
                        default=str,
                    )
                )
            elif command == "suppress":
                db.suppress(normalize_email(args.recipient))
                print("Recipient suppression saved.")
            elif command in {"label-format", "revise-draft"}:
                if not CHANNEL_ID.fullmatch(args.channel_id):
                    raise ConfigError("Invalid YouTube channel ID")
                if command == "label-format":
                    if not 5 <= len(args.evidence) <= 1000 or not (
                        args.content or args.upload
                    ):
                        raise ConfigError(
                            "Provide a format label and its review evidence"
                        )
                    db.label_format(
                        args.channel_id,
                        args.content.strip()[:120] or None,
                        args.upload.strip()[:120] or None,
                        args.evidence.strip(),
                    )
                    print("Format review saved for the next Sheets sync.")
                else:
                    revise_draft(db, args.channel_id, args.reviewed_json)
            elif command == "resolve-send":
                if args.gmail_id is not None and (
                    not args.gmail_id.strip() or len(args.gmail_id) > 256
                ):
                    raise ConfigError("Invalid Gmail message ID")
                db.resolve_send(args.draft_id, args.gmail_id)
                print("Send outcome recorded.")
            else:
                return scheduled(args, db, settings, client)
        return 0
    except (ConfigError, ApiError) as error:
        print(str(error), file=sys.stderr)
    except (psycopg.Error, ValueError, OSError, KeyError) as error:
        print(f"{command} failed ({type(error).__name__})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
