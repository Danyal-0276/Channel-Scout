"""Build redacted source excerpts and check that outreach openings are grounded in them."""

import re

from ..domain import BUSINESS_EMAIL, URL, place_text, text


def evidence_packet(description):
    clean = BUSINESS_EMAIL.sub(
        "[address removed]", URL.sub("[link removed]", description)
    )
    result = {}
    for snippet in re.split(r"[\n]+", clean):
        snippet = text(snippet, 320)
        if len(snippet.split()) >= 6:
            result[f"source-{len(result) + 1}"] = snippet
        if len(result) >= 4:
            break
    return result


def channel_evidence(metadata, *, include_titles=False):
    description = evidence_packet(metadata.get("description", ""))
    if not include_titles:
        return description
    excerpts = [
        "Public upload title: " + title
        for entry in metadata.get("recent_upload_titles", [])[:2]
        if len((title := text(BUSINESS_EMAIL.sub("", URL.sub("", entry)), 150)).split())
        >= 3
    ]
    excerpts.extend(description.values())
    return {f"source-{i}": excerpt for i, excerpt in enumerate(excerpts[:4], 1)}


def grounded_opening(output, evidence):
    opening = re.sub(
        r"^(?:hi|hello|hey|dear)\b[^\n]*\n+",
        "",
        output.body.lstrip(),
        flags=re.IGNORECASE,
    )
    observed = " ".join(re.findall(r"\w+", place_text(opening[:320])))
    boilerplate = {
        "welcome",
        "please",
        "subscribe",
        "channel",
        "youtube",
        "video",
        "videos",
        "latest",
        "thanks",
        "watching",
        "content",
        "here",
        "this",
        "your",
        "with",
        "from",
        "link",
        "address",
        "removed",
    }
    for source in output.evidence_ids:
        words = re.findall(
            r"\w+", place_text(evidence[source].removeprefix("Public upload title: "))
        )
        for phrase in zip(words, words[1:], words[2:]):
            if (
                len(
                    {
                        word
                        for word in phrase
                        if len(word) >= 4 and word not in boilerplate
                    }
                )
                >= 2
                and f" {' '.join(phrase)} " in f" {observed} "
            ):
                return True
    return False
