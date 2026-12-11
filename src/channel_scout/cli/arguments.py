"""Keep command names, flags, defaults, and argument validation in one place."""

import argparse
from pathlib import Path
from uuid import UUID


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
