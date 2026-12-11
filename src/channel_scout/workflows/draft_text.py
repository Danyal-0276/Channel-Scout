"""Produce reviewed outreach copy and keep the grounded fallback available when a model abstains."""

import json
import time

from pydantic import ValidationError

from ..domain import BUSINESS_EMAIL, URL, text, validate_draft
from ..integrations import ApiError
from ..pitches import angle, client_example, template
from .evidence import grounded_opening


def manual_template(channel, sender_name):
    channel = text(
        channel.replace("[address removed]", "").replace("[link removed]", ""), 100
    )
    greet = f"Hi {channel} team," if channel else "Hi there,"
    body = (
        f"{greet}\n\nI offer video editing for YouTube creators. "
        "If you're looking for editing support for an upcoming video, "
        "would you be open to seeing a sample of my work?"
    )
    if sender_name:
        body += f"\n\n{sender_name}"
    evidence = {"source-1": channel or "YouTube channel"}
    output = validate_draft(
        json.dumps(
            {
                "status": "draft",
                "subject": "Video editing for your YouTube channel",
                "body": body,
                "evidence_ids": ["source-1"],
            }
        ),
        evidence,
    )
    return {
        "output": output.model_dump(),
        "provider": "template",
        "model": "manual-email-v1",
        "status": "Pending Approval",
    }


def generate_draft(state, *, personalized, now, primary, fallback, offer, sender_name):
    if personalized:
        category, guidance = angle(state["lead"], now)
        channel = text(
            BUSINESS_EMAIL.sub(
                "", URL.sub("", state["lead"]["metadata"].get("title", ""))
            ),
            100,
        )
        evidence = state["evidence"]
        for attempt, model in enumerate((primary, fallback or primary)):
            try:
                raw = model.draft(
                    offer,
                    channel,
                    evidence,
                    example=client_example(category),
                    category=category,
                    guidance=guidance,
                )
                output = validate_draft(raw, evidence)
                if (
                    output.status != "draft"
                    or not grounded_opening(output, evidence)
                    or len(output.body) > 650
                ):
                    continue
                output.body = template(
                    category, channel, output.body.strip(), sender_name
                )
                return {
                    "output": output.model_dump(),
                    "provider": model.provider,
                    "model": model.model,
                    "status": "Pending Approval",
                }
            except ApiError as error:
                if error.status == 400:
                    continue
                if error.retryable and not fallback:
                    if (
                        error.code == "rate_limited"
                        and attempt == 0
                        and 0 < error.delay <= 45
                    ):
                        time.sleep(error.delay + 1)
                        continue
                    break
                if not error.retryable:
                    raise
            except ValueError:
                continue
        # Keep a reviewable, grounded draft when the model abstains or is throttled.
        for source, snippet in evidence.items():
            if not snippet.startswith("Public upload title: "):
                continue
            title = snippet.removeprefix("Public upload title: ").strip()
            idea = {
                "Single Format": "I could use that topic for a companion cut in a second format, with its own opening.",
                "Slow Uploads": "I could turn a focused section on that topic into a standalone cut between releases.",
                "Normal Uploads": "I could build a repeatable opening around the episode question for the next installment.",
                "Default": "I could open a sample edit with the question behind that title, then cut directly to the explanation.",
            }[category]
            personal = f'Your upload "{title}" caught my attention. {idea}'
            try:
                output = validate_draft(
                    json.dumps(
                        {
                            "status": "draft",
                            "subject": text(f"An edit idea for {title}", 95),
                            "body": personal,
                            "evidence_ids": [source],
                        }
                    ),
                    evidence,
                )
            except ValueError:
                continue
            output.body = template(category, channel, personal, sender_name)
            return {
                "output": output.model_dump(),
                "provider": "template",
                "model": "grounded-title-v1",
                "status": "Pending Approval",
            }
        return {"status": "Needs Review", "delay_hours": 12}
    model = primary
    channel = text(
        BUSINESS_EMAIL.sub(
            "[address removed]",
            URL.sub("[link removed]", state["lead"]["metadata"].get("title", "")),
        ),
        150,
    )
    manual = state["contact_status"] == "Manual contact"

    def unready():
        return manual_template(channel, sender_name) if manual else {"status": "Needs Review"}

    if manual and not state["evidence"]:
        return unready()
    tries = 0
    while tries < 2:
        tries += 1
        try:
            raw = (
                model.draft(offer, channel, state["evidence"], manual=True)
                if manual
                else model.draft(offer, channel, state["evidence"])
            )
        except ApiError as error:
            if not error.retryable:
                if manual:
                    return unready()
                raise
            if tries == 1 and fallback:
                model = fallback
                continue
            if manual:
                return unready()
            return {
                "status": "Draft deferred",
                "deferred": True,
                "delay_hours": max(1, error.delay / 3600),
            }
        try:
            output = validate_draft(raw, state["evidence"])
        except ValidationError:
            if tries == 1:
                continue
            return unready()
        except ValueError:
            return unready()
        if output.status == "abstain":
            return unready()
        if manual and not grounded_opening(output, state["evidence"]):
            if tries == 1:
                continue
            return unready()
        if sender_name:
            output.body = f"{output.body.rstrip()}\n\n{sender_name}"
            try:
                output = validate_draft(output.model_dump_json(), state["evidence"])
            except ValueError:
                return unready()
        return {
            "output": output.model_dump(),
            "provider": model.provider,
            "model": model.model,
            "status": "Pending Approval",
        }
    return unready()
