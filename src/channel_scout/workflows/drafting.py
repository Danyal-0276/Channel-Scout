"""Wire contact, generation, and persistence into the LangGraph drafting workflow."""

from datetime import timedelta
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ..domain import fingerprint, text
from ..integrations import read_contact_page
from ..pitches import angle
from .draft_contacts import collect_contact
from .draft_text import generate_draft
from .evidence import channel_evidence, evidence_packet


class DraftState(TypedDict, total=False):
    lead: dict
    email: str
    source: str
    contact_status: str
    evidence: dict[str, str]
    draft_key: str
    status: str
    output: dict
    category: str
    provider: str
    model: str
    delay_hours: float
    deferred: bool


def drafting_graph(
    db,
    primary,
    fallback,
    offer,
    hosts,
    now,
    fetch=read_contact_page,
    *,
    sender_name="",
    personalized=False,
):
    def contact(state):
        return collect_contact(
            state, db=db, primary=primary, fallback=fallback, offer=offer,
            hosts=hosts, fetch=fetch, sender_name=sender_name,
        )

    def prepare(state):
        if personalized:
            lead = state["lead"]
            if lead.get("draft_status") == "Pending Approval" and lead.get(
                "contact_email"
            ):
                prior = db.latest_draft(lead["id"])
                archived_at = lead.get("archive_updated_at")
                if (
                    prior
                    and prior["recipient"] == lead["contact_email"]
                    and (not archived_at or prior["created_at"] > archived_at)
                ):
                    return {
                        "email": lead["contact_email"],
                        "source": lead.get("contact_source"),
                        "contact_status": lead["contact_status"],
                        "status": "Pending Approval",
                        "delay_hours": 24,
                    }
        lead = state["lead"]
        if (
            personalized
            and lead.get("contact_status") == "Verified public contact"
            and lead.get("contact_email")
            and lead.get("contact_source")
        ):
            packet = {
                "email": lead["contact_email"],
                "source": lead["contact_source"],
                "contact_status": "Verified public contact",
                "delay_hours": 24,
            }
        else:
            packet = contact(state)
        if not personalized or not packet.get("email"):
            return packet
        lead = state["lead"]
        metadata = lead["metadata"]
        category, guidance = angle(lead, now)
        evidence = channel_evidence(metadata, include_titles=True)
        for video in metadata.get("recent_videos", [])[:3]:
            title = text(video["title"], 150)
            excerpts = list(evidence_packet(video.get("description", "")).values())
            evidence["video-" + video["id"]] = text(
                title + ". " + " ".join(excerpts[:1]), 430
            )
        key = fingerprint(
            "channel-pitch-v1",
            category,
            guidance,
            evidence,
            metadata.get("title"),
            sender_name,
            offer,
            lead["id"],
            packet["email"],
            str(lead.get("archive_updated_at")),
        )
        key = f"pitch-v1:{category}:{key}"
        prior = db.latest_draft(lead["id"])
        status = (
            "Pending Approval"
            if prior and prior["fingerprint"] in {key, key + ":reviewed"}
            else ""
        )
        packet.update(
            evidence=evidence,
            draft_key=key,
            category=category,
            status=status if evidence else "Needs Review",
        )
        return packet

    def generate(state):
        return generate_draft(
            state, personalized=personalized, now=now, primary=primary,
            fallback=fallback, offer=offer, sender_name=sender_name,
        )

    def persist(state):
        from ..domain import DraftOutput

        channel_id = state["lead"]["id"]
        with db.conn.transaction():
            if personalized:
                # Recheck the address and send state after generation, which can take time.
                db.lock_transaction("delivery")
                current = db.execute(
                    "SELECT contact_email,archive_reason FROM channels WHERE id=%s FOR UPDATE",
                    (channel_id,),
                ).fetchone()
                if current["archive_reason"] or current["contact_email"] != state[
                    "lead"
                ].get("contact_email"):
                    return {}
                if db.execute(
                    "SELECT 1 FROM send_attempts WHERE channel_id=%s AND status<>'Rejected'",
                    (channel_id,),
                ).fetchone():
                    return {}
            if "output" in state:
                db.save_draft(
                    channel_id,
                    state["email"],
                    DraftOutput.model_validate(state["output"]),
                    state["draft_key"],
                    state["provider"],
                    state["model"],
                )
            db.draft_result(
                channel_id,
                state.get("email"),
                state.get("source"),
                state["contact_status"],
                state["status"],
                now + timedelta(hours=state.get("delay_hours", 24)),
            )
        return {}

    graph = StateGraph(DraftState)
    graph.add_node("contact", prepare)
    graph.add_node("generate", generate)
    graph.add_node("persist", persist)
    graph.add_edge(START, "contact")
    graph.add_conditional_edges(
        "contact",
        lambda state: "persist" if state["status"] else "generate",
        {"persist": "persist", "generate": "generate"},
    )
    graph.add_edge("generate", "persist")
    graph.add_edge("persist", END)
    return graph.compile()
