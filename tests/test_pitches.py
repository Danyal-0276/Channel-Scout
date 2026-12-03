from datetime import datetime, timedelta, timezone

import pytest

from channel_scout.pitches import REELS, LONG_FORM, angle, client_example, template, video_format


@pytest.mark.parametrize("days,category", [
    ([0], "Default"), ([2, 30, 65], "Slow Uploads"), ([1, 8, 15], "Normal Uploads"),
    ([1, 10, 30], "Default"),
])
def test_observed_upload_cadence(days, category):
    now = datetime.now(timezone.utc)
    publications = [(now - timedelta(days=n)).isoformat() for n in days]
    assert angle({"metadata": {"publications": publications}}, now)[0] == category


def test_single_format_requires_positive_evidence():
    video = {"title": "Making paper", "duration": "PT1M"}
    assert video_format(video) == ""
    video["title"] += " #shorts"
    assert video_format(video) == "Shorts"
    lead = {"metadata": {"recent_videos": [video] * 3}}
    assert angle(lead, datetime.now(timezone.utc))[0] == "Single Format"
    for category in ("Default", "Slow Uploads", "Normal Uploads", "Single Format"):
        assert "{{personal}}" in client_example(category)
        body = template(category, "Channel", "Specific observation.", "Abdullah")
        assert REELS in body and LONG_FORM in body and body.endswith("Abdullah")
