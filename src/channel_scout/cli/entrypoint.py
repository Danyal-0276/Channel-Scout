"""Dispatch CLI commands and manage provider and database connection lifetimes."""

import json
import os
import sys

import httpx
import psycopg

from ..config import ConfigError, Settings
from ..db import Database
from ..domain import CHANNEL_ID, OUTREACH_WINDOW_LABEL, normalize_email
from ..integrations import ApiError
from ..operator_settings import setup_settings
from ..outreach import export_review_csv, outreach_window_open
from .arguments import parser
from .clients import sheets_client
from .maintenance import doctor, revise_draft
from .scheduled import scheduled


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
