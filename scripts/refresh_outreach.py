"""Refresh existing unsent pitches from current public video metadata without sending mail."""
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import time

import httpx
from psycopg.types.json import Jsonb

from channel_scout.cli import model_clients, sheets_client
from channel_scout.config import Settings
from channel_scout.db import Database
from channel_scout.integrations import YouTube
from channel_scout.operator_settings import draft_profile, read_settings
from channel_scout.pitches import video_packet
from channel_scout.workflows import drafting_graph


def main():
    cfg = Settings(Path.cwd())
    with Database(cfg.postgres()) as db, httpx.Client(timeout=35, trust_env=False) as client:
        sheets = sheets_client(cfg, client)
        controls = read_settings(sheets)
        if controls.get("Prepare outreach drafts") != "Yes":
            raise RuntimeError("Draft preparation is paused.")
        offer, sender = draft_profile(controls, cfg)
        primary, fallback = model_clients(cfg, client)
        graph = drafting_graph(db, primary, fallback, offer, set(), datetime.now(timezone.utc),
                               sender_name=sender, personalized=True)
        youtube = YouTube(client, cfg.require("YOUTUBE_API_KEY"), lambda bucket: db.reserve(
            bucket, cfg.integer("YOUTUBE_GENERAL_BUDGET", 9000, 1, 1000000)))
        targets = db.execute("""SELECT c.* FROM channels c JOIN LATERAL (
            SELECT fingerprint FROM drafts WHERE channel_id=c.id ORDER BY created_at DESC,id DESC LIMIT 1
            ) d ON true WHERE c.archive_reason IS NULL AND c.contact_email IS NOT NULL
            AND c.contact_status IN ('Verified public contact','Manual contact')
            AND d.fingerprint NOT LIKE 'pitch-v1:%%'
            AND NOT EXISTS (SELECT 1 FROM send_attempts s WHERE s.channel_id=c.id AND s.status<>'Rejected')
            ORDER BY c.id""").fetchall()
        playlists = {item["id"]:item.get("contentDetails",{}).get("relatedPlaylists",{}).get("uploads")
                     for item in youtube.channels([row["id"] for row in targets])}
        counts = Counter()
        print(f"Unsent drafts to refresh: {len(targets)}", flush=True)
        for i, lead in enumerate(targets, 1):
            playlist = playlists.get(lead["id"])
            if playlist and lead["metadata"]:
                dates, _, titles, ids = youtube.uploads(playlist, page_limit=1)
                videos = video_packet(ids, youtube.public_video_descriptions(ids), lead["id"])
                extra = {"publications": dates[:4], "recent_upload_titles": titles, "recent_videos": videos}
                db.execute("""UPDATE channels SET metadata=metadata || %s WHERE id=%s AND metadata=%s""",
                           (Jsonb(extra), lead["id"], Jsonb(lead["metadata"])))
                lead["metadata"] = {**lead["metadata"], **extra}
            result = graph.invoke({"lead":lead})
            counts[result.get("provider", result.get("status","Skipped"))] += 1
            if i % 10 == 0:
                print(i, dict(counts), flush=True)
            time.sleep(1)
        print("Finished",dict(counts),flush=True)


if __name__ == "__main__":
    main()
