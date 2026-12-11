"""Define the model output contract and validate draft content against its evidence."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .contacts import BUSINESS_EMAIL, URL
from .values import place_text


class DraftOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["draft", "abstain"]
    subject: str = Field(max_length=100)
    body: str = Field(max_length=1600)
    evidence_ids: list[str] = Field(max_length=4)


def validate_draft(raw: str, evidence: dict[str, str]) -> DraftOutput:
    result = DraftOutput.model_validate_json(raw)
    if result.status == "abstain":
        if result.subject or result.body or result.evidence_ids:
            raise ValueError("invalid_abstention")
        return result
    copy = place_text(result.subject + " " + result.body)
    if (
        not result.subject.strip()
        or not result.body.strip()
        or not result.evidence_ids
        or any(character in result.subject for character in "\r\n\x00")
        or any(ord(c) < 32 and c not in "\r\n\t" for c in result.body)
        or not set(result.evidence_ids) <= evidence.keys()
        or re.search(r"\bsource-\d+\b", copy)
        or re.search(
            r"\bi(?:'ve| have)?\s+(?:recently\s+)?(?:watched|listened|followed|subscribed|enjoyed)\b",
            copy,
        )
        or BUSINESS_EMAIL.search(result.subject + " " + result.body)
        or URL.search(result.subject + " " + result.body)
    ):
        raise ValueError("invalid_draft_content")
    return result
