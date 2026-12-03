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

def test_personalized_refresh_preserves_the_draft_already_in_review():
    from contextlib import nullcontext
    from types import SimpleNamespace

    from channel_scout.workflows import drafting_graph

    now = datetime.now(timezone.utc)
    public_contact = "booking@example.com"
    writes = []
    database = SimpleNamespace(
        conn=SimpleNamespace(transaction=nullcontext),
        lock_transaction=lambda _: None,
        latest_draft=lambda _: {"recipient": public_contact, "created_at": now - timedelta(days=1)},
        execute=lambda query, _: SimpleNamespace(fetchone=lambda: (
            {"contact_email": public_contact, "archive_reason": None}
            if "FOR UPDATE" in query else None
        )),
        draft_result=lambda *args: writes.append(args),
    )
    lead = {"id": "test-channel", "draft_status": "Pending Approval", "contact_email": public_contact,
            "contact_status": "Verified public contact", "contact_source": "https://example.com",
            "metadata": {"title": "Updated title", "recent_upload_titles": ["A completely different latest video"]}}
    graph = drafting_graph(database, None, None, "Editing", set(), now, personalized=True)
    result = graph.invoke({"lead": lead})
    assert result["status"] == "Pending Approval"
    assert "output" not in result
    assert len(writes) == 1 and writes[0][4] == "Pending Approval"


@pytest.mark.parametrize("category", ["Default", "Slow Uploads", "Normal Uploads", "Single Format"])
def test_personalized_request_contains_explicit_category_and_only_its_template(category):
    import json

    import httpx

    from channel_scout.integrations import Model

    example = client_example(category)
    evidence = {"source-1": "Public upload title: Repairing a century-old mill"}

    def reply(request):
        payload = json.loads(request.content)
        messages = payload["messages"]
        assert "Category playbook" in messages[0]["content"]
        assert "Workflow" in messages[0]["content"]
        context = json.loads(messages[1]["content"])
        assert context["category"] == category
        assert context["client_template"] == example
        assert context["category_guidance"] == "A verified category hint."
        assert context["evidence"] == evidence
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        model = Model(client, "groq", "fixture")
        model.draft("Editing", "The mill channel", evidence, example=example,
                    category=category, guidance="A verified category hint.")
