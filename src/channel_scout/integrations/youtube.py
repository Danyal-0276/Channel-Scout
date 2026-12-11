"""Read public search results, channel metadata, and uploads through the YouTube Data API."""

from ..domain import CHANNEL_ID, search_topic, text
from .http import request


class YouTube:
    def __init__(self, client, key, reserve):
        self.client, self.key, self.reserve = client, key, reserve

    def get(self, endpoint, **params):
        bucket = "search" if endpoint == "search" else "general"
        return request(
            self.client,
            "youtube",
            "GET",
            f"https://www.googleapis.com/youtube/v3/{endpoint}",
            params={**params, "key": self.key},
            before=lambda: self.reserve(bucket),
        )

    def search(self, keywords, pages):
        matches = {}
        hits = 0
        token = ""
        query = search_topic(keywords["query"], keywords.get("criteria", {}))
        ordering = {"order": "date"} if keywords.get("recent_first") else {}
        for _ in range(pages):
            response = self.get(
                "search",
                part="snippet",
                type=keywords["mode"],
                q=query,
                maxResults=50,
                **ordering,
                **({"pageToken": token} if token else {}),
            )
            for item in response.get("items", []):
                hits += 1
                ids = item.get("id", {})
                channel_id = ids.get("channelId") or item.get("snippet", {}).get(
                    "channelId", ""
                )
                if CHANNEL_ID.fullmatch(channel_id):
                    matches.setdefault(channel_id, ids.get("videoId"))
            token = response.get("nextPageToken")
            if not token:
                break
        return matches, hits

    def channels(self, channel_ids):
        items = []
        for position in range(0, len(channel_ids), 50):
            batch = channel_ids[position : position + 50]
            items.extend(
                self.get(
                    "channels",
                    part="snippet,statistics,contentDetails",
                    id=",".join(batch),
                ).get("items", [])
            )
        return items

    def uploads(self, playlist, *, page_limit=3):
        result = {}
        titles = {}
        token = ""
        for _ in range(page_limit):
            response = self.get(
                "playlistItems",
                part="contentDetails,status,snippet",
                maxResults=50,
                fields="nextPageToken,items(contentDetails(videoId,videoPublishedAt),status(privacyStatus),snippet(title))",
                playlistId=playlist,
                **({"pageToken": token} if token else {}),
            )
            for item in response.get("items", []):
                details = item.get("contentDetails", {})
                privacy = item.get("status", {}).get("privacyStatus")
                if (
                    privacy == "public"
                    and details.get("videoId")
                    and details.get("videoPublishedAt")
                ):
                    video_id = details["videoId"]
                    result[video_id] = details["videoPublishedAt"]
                    title = text(item.get("snippet", {}).get("title"), 150)
                    if title:
                        titles[video_id] = title
            token = response.get("nextPageToken")
            if not token:
                break
        latest = sorted(result, key=result.__getitem__, reverse=True)[:3]
        return (
            list(result.values()),
            not token,
            [titles[video_id] for video_id in latest if video_id in titles],
            latest,
        )

    def public_video_descriptions(self, video_ids):
        items = {}
        for position in range(0, len(video_ids), 50):
            batch = video_ids[position : position + 50]
            result = self.get(
                "videos",
                part="snippet,status,contentDetails",
                id=",".join(batch),
                fields="items(id,snippet(channelId,title,description),contentDetails(duration),status(privacyStatus))",
            )
            items.update(
                (
                    item["id"],
                    {
                        **item["snippet"],
                        "duration": item.get("contentDetails", {}).get("duration", ""),
                    },
                )
                for item in result.get("items", [])
                if item.get("status", {}).get("privacyStatus") == "public"
                and "snippet" in item
            )
        return items
