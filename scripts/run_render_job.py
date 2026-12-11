import argparse
from pathlib import Path

import httpx
import psycopg

from channel_scout.cli import main as run_cli, sheets_client
from channel_scout.config import ConfigError, Settings
from channel_scout.db import Database
from channel_scout.domain import parse_keywords
from channel_scout.integrations import ApiError, GoogleToken, KEYWORD_LAST, LEAD_HEADERS, LEAD_LAST, RUN_HEADERS


def check(job, settings):
    with Database(settings.postgres()) as db, httpx.Client(timeout=15, trust_env=False) as client:
        ready = db.execute(
            """SELECT current_schema() AS schema, NOT r.rolsuper AS restricted
                 FROM pg_roles r WHERE r.rolname=current_user"""
        ).fetchone()
        migrations = {row["name"] for row in db.execute("SELECT name FROM schema_migrations")}
        required = {p.name for p in (settings.root / "migrations").glob("*.sql")}
        if ready["schema"] != "channelscout" or not ready["restricted"] or not required <= migrations:
            raise ConfigError("Expected the migrated ChannelScout schema and a restricted runtime login")
        sheet = sheets_client(settings, client)
        if sheet.rows(f"'Leads'!A1:{LEAD_LAST}1") != [LEAD_HEADERS] or sheet.rows("'Run Log'!A1:M1") != [RUN_HEADERS]:
            raise ConfigError("Unexpected Leads or Run Log headers")
        if job in {"prepare", "manual-drafts"}:
            settings.require("YOUTUBE_API_KEY")
            settings.require("GROQ_API_KEY")
            if job == "manual-drafts":
                print("Render manual drafting preflight passed. Sheets, database, and model configuration verified.")
                return
            profiles, invalid = parse_keywords(sheet.rows(f"'Keywords'!A1:{KEYWORD_LAST}"))
            print(f"Render preparation preflight passed. Enabled searches: {len(profiles)}. Invalid rows: {invalid}.")
        else:
            sheet.verified_approvals()
            GoogleToken.gmail(settings).headers()
            print("Render sender preflight passed. Sheets approval and Gmail OAuth verified.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("job", choices=("prepare", "manual-drafts", "send"))
    args = parser.parse_args()
    settings = Settings(Path.cwd())
    try:
        active = settings.flag("CHANNELSCOUT_RENDER_ACTIVE")
        if settings.require("POSTGRES_SSLMODE") != "verify-full":
            raise ConfigError("Render requires PostgreSQL verify-full TLS")
        if not (settings.root / settings.require("POSTGRES_SSLROOTCERT")).is_file():
            raise ConfigError("Supabase CA certificate is missing")
        if not active:
            check(args.job, settings)
            return 0
        if args.job == "send":
            return run_cli(["send-approved", "--scheduled"])
        if args.job == "manual-drafts":
            results = [
                run_cli(["draft", "--prepare-cycle", "--scope", "existing", "--intake"]),
                run_cli(["sync-sheets", "--drain", "--existing-only", "--publish-intake"]),
            ]
        else:
            results = [
                run_cli(["discover", "--rolling"]),
                run_cli(["draft", "--prepare-cycle", "--scope", "public"]),
                run_cli(["sync-sheets", "--drain"]),
            ]
        return int(any(results))
    except (ApiError, ConfigError) as error:
        print(str(error))
    except (psycopg.Error, httpx.HTTPError, OSError, ValueError) as error:
        print(f"Render job failed ({type(error).__name__})")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
