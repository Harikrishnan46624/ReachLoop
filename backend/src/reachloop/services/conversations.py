"""The WhatsApp conversation: answers to buttons, list choices, finished Flows and greetings.

Rules decide every answer here; no model is involved. Typed messages go to the WhatsApp assistant
(services/assistant.py) when it is on; it picks one of these answers (visit times, the brochure,
directions, the visit) by intent and they run through run_intent(), so a tap and a typed request
get the same answer. Every reply queued here is also written to the contact's timeline.

The inbox calls Conversation.answer() inside
the transaction that stores the person's message. It makes the change the request asks for
(book, move or cancel a campus visit, stop calls, open a counsellor task) and queues the answer as
a whatsapp_reply journey job, which the worker sends (services/journeys.py). Answers go out
inside the 24-hour service window the person's own message opened, so they are free and need no
approved template.

A visit is booked in two taps with no state kept between messages: the list of times carries
"visit_slot:<id>", and the "how many people" buttons carry "visit_people:<id>:<n>". Where Flows
are turned on (the platform's number only: that is where they are published), the visit and
course enquiry forms open inside WhatsApp instead.

A workspace's WhatsApp details (website, brochure link, campus location) make the answers
richer: a map pin, the brochure as a PDF, a link button. Without them the answer says a
counsellor will follow up, and a task asks one to.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import exists, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.channels.whatsapp import (
    HTTPS_URL,
    ButtonsReply,
    DocumentReply,
    FlowReply,
    LinkReply,
    ListReply,
    ListRow,
    PlaceReply,
    ReplyButton,
    SessionContent,
    TextReply,
    clip,
    fit,
)
from reachloop.channels.whatsapp_cloud import InboundMessage
from reachloop.db.models import (
    CampaignContact,
    Contact,
    JourneyJob,
    Task,
    VisitBooking,
    VisitSlot,
    Workspace,
)
from reachloop.domain.campaigns.spec import Anchor, CampaignSpec, PlaybookAction
from reachloop.domain.compliance.rules import IST
from reachloop.domain.replies import Ask, Intent, Reply, ReplyAction
from reachloop.security.crypto import FieldCipher
from reachloop.services.agent_calls import SLOT_LEAD_TIME
from reachloop.services.calls import load_spec
from reachloop.services.common import Actor, audit
from reachloop.services.contact_memory import contents_kind, contents_text, record_turn
from reachloop.services.lead_scores import rescore

logger = logging.getLogger("reachloop.whatsapp")

CONVERSATION_ACTOR = Actor("system", "whatsapp-conversation", "owner")
MAX_LISTED_SLOTS = 10  # a WhatsApp list holds ten rows
ACK_EVERY = timedelta(hours=12)  # free text is acknowledged at most this often per person
BOOKING_TASK_DUE = timedelta(minutes=15)
REPLY_TASK_DUE = timedelta(hours=1)
FEEDBACK_RATING = {
    Intent.FEEDBACK_GREAT: "great",
    Intent.FEEDBACK_OKAY: "okay",
    Intent.FEEDBACK_POOR: "poor",
}
PROFILE_KEY = "whatsapp_profile"

OPT_OUT_HINT = "Reply STOP to stop messages"


# --- The workspace's WhatsApp details --------------------------------------------------------


class _Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Campus(_Profile):
    name: str | None = Field(None, min_length=1, max_length=100)
    address: str | None = Field(None, min_length=1, max_length=300)
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)


MAX_DOCUMENTS = 20


class SharedDocument(_Profile):
    """A document a counsellor can send from the console: a fee sheet, a hostel guide, a form."""

    name: str = Field(min_length=1, max_length=60)
    url: str = Field(pattern=HTTPS_URL)

    @property
    def filename(self) -> str:
        name = fit(self.name, 236)
        return name if name.lower().endswith(".pdf") else f"{name}.pdf"


class WhatsAppProfile(_Profile):
    """What the conversation can share: kept in the workspace's settings."""

    website_url: str | None = Field(None, pattern=HTTPS_URL)
    brochure_url: str | None = Field(None, pattern=HTTPS_URL)
    campus: Campus = Campus()
    # More documents for counsellors to send by hand; the brochure above is the one buttons send.
    documents: tuple[SharedDocument, ...] = Field((), max_length=MAX_DOCUMENTS)

    @model_validator(mode="after")
    def _distinct_names(self) -> WhatsAppProfile:
        names = [d.name.strip().lower() for d in self.documents]
        if len(set(names)) != len(names):
            raise ValueError("two documents have the same name")
        return self

    @property
    def pin(self) -> tuple[float, float] | None:
        if self.campus.latitude is None or self.campus.longitude is None:
            return None
        return self.campus.latitude, self.campus.longitude


async def load_profile(session: AsyncSession, workspace_id: uuid.UUID) -> WhatsAppProfile:
    settings = await session.scalar(select(Workspace.settings).where(Workspace.id == workspace_id)) or {}
    try:
        return WhatsAppProfile.model_validate(settings.get(PROFILE_KEY) or {})
    except ValueError:
        logger.warning("stored WhatsApp details do not validate; using none")
        return WhatsAppProfile()


async def save_profile(
    session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, profile: WhatsAppProfile
) -> WhatsAppProfile:
    workspace = await session.get(Workspace, workspace_id, with_for_update=True)
    assert workspace is not None
    workspace.settings = {**(workspace.settings or {}), PROFILE_KEY: profile.model_dump(mode="json")}
    audit(
        session,
        workspace_id,
        actor,
        "whatsapp_profile.updated",
        target_type="workspace",
        target_id=workspace_id,
        data={
            "website": profile.website_url is not None,
            "brochure": profile.brochure_url is not None,
            "pin": profile.pin is not None,
            "documents": len(profile.documents),
        },
    )
    return profile


# --- Wording ---------------------------------------------------------------------------------


def short_time(moment: datetime) -> str:
    """ "Sat 12 Dec, 10:00 AM" in IST: fits a list row's 24 characters."""
    return moment.astimezone(IST).strftime("%a %d %b, %I:%M %p").replace(" 0", " ")


def long_time(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%A %d %B, %I:%M %p").replace(" 0", " ")


def first_name(name: str | None) -> str:
    parts = (name or "").split()
    return fit(parts[0], 30) if parts else "there"


def people(count: int) -> str:
    return "1 person" if count == 1 else f"{count} people"


def _button(intent: Intent | str, title: str) -> ReplyButton:
    return ReplyButton(id=str(intent), title=title)


BOOK = _button(Intent.BOOK_VISIT, "Book a campus visit")
CALL_ME = _button("call_me_back", "Call me back")
COUNSELLOR = _button("call_me_back", "Talk to a counsellor")
MENU = _button(Intent.MENU, "Main menu")
BROCHURE = _button(Intent.BROCHURE, "Get the brochure")
DIRECTIONS = _button(Intent.DIRECTIONS, "Get directions")
CHANGE = _button(Intent.RESCHEDULE, "Change the time")
CANCEL = _button(Intent.CANCEL_VISIT, "Cancel the visit")


def menu(name: str | None, institution: str, *, has_visit: bool) -> ListReply:
    rows = [
        ListRow(
            id=Intent.BOOK_VISIT.value,
            title="Book a campus visit",
            description="Pick a day and time that suits you",
        ),
        *(
            [
                ListRow(
                    id=Intent.MY_VISIT.value,
                    title="My visit",
                    description="See, change or cancel your booking",
                )
            ]
            if has_visit
            else []
        ),
        ListRow(id=Intent.BROCHURE.value, title="Courses and fees", description="Get the brochure"),
        ListRow(
            id=Intent.COURSES.value, title="Course enquiry", description="Tell us what you are looking for"
        ),
        ListRow(id=Intent.DIRECTIONS.value, title="Directions", description="How to reach the campus"),
        ListRow(id="call_me_back", title="Talk to a counsellor", description="We will call you back"),
        ListRow(id="stop", title="Stop messages", description="No more WhatsApp messages from us"),
    ]
    return ListReply(
        header=fit(institution, 60),
        body=f"Hi {first_name(name)}! 👋 How can we help you today?",
        footer=OPT_OUT_HINT,
        button="Choose an option",
        rows=tuple(rows),
    )


def slot_row(slot: VisitSlot) -> ListRow:
    left = slot.capacity - slot.booked
    return ListRow(
        id=f"{Intent.PICK_SLOT}:{slot.id}",
        title=fit(short_time(slot.starts_at), 24),
        description=fit(f"{slot.label} · {left} place{'s' if left != 1 else ''} left", 72),
    )


def times_list(institution: str, slots: list[VisitSlot], *, current: datetime | None) -> ListReply:
    body = f"Here are the next open times at {institution}. Pick the one that suits you."
    if current is not None:
        body = f"Your visit is on {long_time(current)}. Pick a new time and we will move it."
    return ListReply(
        header="Change your visit" if current is not None else "Book a campus visit",
        body=fit(body, 1024),
        button="See times",
        rows=tuple(slot_row(s) for s in slots),
    )


def visit_form(institution: str, slots: list[VisitSlot], token: str) -> FlowReply:
    return FlowReply(
        header="Book a campus visit",
        body=fit(f"Choose a time to visit {institution}. It takes less than a minute.", 1024),
        button="Pick a time",
        flow="visit_booking",
        screen="BOOK_VISIT",
        data={
            "institution_name": fit(institution, 80),
            "slots": [
                {"id": str(s.id), "title": short_time(s.starts_at), "description": slot_row(s).description}
                for s in slots
            ],
        },
        token=token,
    )


NO_TIMES = ButtonsReply(
    body="There are no open visit times right now. Would you like a counsellor to call you to arrange one?",
    buttons=(_button("call_me_back", "Yes, call me"), MENU),
)
TIME_GONE = ButtonsReply(
    body="Sorry, that time is no longer available. Would you like to see the other times?",
    buttons=(_button(Intent.BOOK_VISIT, "See other times"), CALL_ME),
)
NO_VISIT = ButtonsReply(
    body="We could not find an upcoming visit for you. Would you like to book one?",
    buttons=(BOOK, CALL_ME),
)


def how_many(slot: VisitSlot) -> ButtonsReply:
    left = slot.capacity - slot.booked
    choices = [n for n in (1, 2, 3) if n <= left]
    return ButtonsReply(
        body=f"How many people are coming on {long_time(slot.starts_at)}? Parents and students both count.",
        buttons=tuple(_button(f"{Intent.PICK_PEOPLE}:{slot.id}:{n}", people(n)) for n in choices),
    )


def booked(institution: str, slot: VisitSlot, visitors: int, *, moved: bool, reminder: bool) -> ButtonsReply:
    lead = "Your visit has been moved! ✅" if moved else "You're booked! 🎉"
    tail = "\n\nWe will send you a reminder the day before." if reminder else ""
    body = (
        f"{lead}\n\n📅 {long_time(slot.starts_at)}\n📍 {fit(institution, 200)}\n👥 {people(visitors)}{tail}"
    )
    return ButtonsReply(body=body, buttons=(DIRECTIONS, CHANGE, CANCEL))


def your_visit(institution: str, slot: VisitSlot, visitors: int) -> ButtonsReply:
    body = (
        f"Your campus visit:\n\n📅 {long_time(slot.starts_at)}\n📍 {fit(institution, 200)}\n"
        f"👥 {people(visitors)}"
    )
    return ButtonsReply(body=body, buttons=(DIRECTIONS, CHANGE, CANCEL))


def directions(institution: str, profile: WhatsAppProfile) -> list[SessionContent]:
    campus = profile.campus
    if (pin := profile.pin) is not None:
        return [
            PlaceReply(
                latitude=pin[0],
                longitude=pin[1],
                name=fit(campus.name or institution, 100),
                address=campus.address,
            )
        ]
    if campus.address:
        return [TextReply(body=f"📍 {fit(campus.name or institution, 100)}\n{campus.address}")]
    return []


def brochure(institution: str, profile: WhatsAppProfile) -> list[SessionContent]:
    if profile.brochure_url:
        return [
            DocumentReply(
                url=profile.brochure_url,
                filename=fit(f"{institution} brochure.pdf", 240),
                caption=fit(
                    f"Here is the {institution} brochure with courses, fees and scholarships. 📘", 1024
                ),
            ),
            ButtonsReply(body="Would you like to see the campus for yourself?", buttons=(BOOK, COUNSELLOR)),
        ]
    if profile.website_url:
        return [
            LinkReply(
                body=fit(f"Courses, fees and scholarships at {institution} are all on our website.", 1024),
                button="Open the website",
                url=profile.website_url,
            )
        ]
    return []


def enquiry_form(institution: str, token: str) -> FlowReply:
    return FlowReply(
        header="Course enquiry",
        body=fit(
            f"Tell us what you are looking for and a counsellor from {institution} will get back to you.",
            1024,
        ),
        button="Start",
        flow="course_enquiry",
        screen="ENQUIRY",
        data={"institution_name": fit(institution, 80)},
        token=token,
    )


def acknowledgement(institution: str) -> ButtonsReply:
    return ButtonsReply(
        body=clip(
            f"Thanks for your message! A counsellor from {institution} will reply soon."
            "\n\nMeanwhile, you can:",
            1024,
        ),
        buttons=(BOOK, BROCHURE, MENU),
    )


# --- Answering -------------------------------------------------------------------------------


@dataclass
class Talk:
    """What an answer needs to know: who, which campaign, and the message (or call) it answers."""

    workspace_id: uuid.UUID
    contact: Contact
    campaign_id: uuid.UUID
    campaign_version_id: uuid.UUID
    spec: CampaignSpec
    institution: str
    profile: WhatsAppProfile
    ref: str  # the provider's id of the message answered, or another unique id of the turn
    received_at: datetime  # when the person's last message opened the service window
    own_number: str | None  # the workspace's own number the person wrote to; None: the platform's
    now: datetime
    cipher: FieldCipher | None = None  # writes the reply to the timeline when given

    @property
    def flows(self) -> bool:
        return self.own_number is None


@dataclass
class Answer:
    label: str
    contents: list[SessionContent]
    note: dict[str, Any]


_Answer = Answer


class Conversation:
    def __init__(self, *, flows: bool = False) -> None:
        # Flows are published on the platform's business account; see `reachloop whatsapp publish-flows`.
        self._flows = flows

    async def answer(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        contact: Contact,
        event: InboundMessage,
        reply: Reply,
        *,
        own_number: str | None,
        campaign_id: uuid.UUID | None,
        now: datetime,
        callback_at: datetime | None = None,
        cipher: FieldCipher | None = None,
    ) -> dict[str, Any]:
        """Act on a reply and queue the answer. Returns what was done, for the event's record."""
        talk = await self.talk_for(
            session,
            workspace_id,
            contact,
            ref=event.message_id,
            received_at=event.at,
            own_number=own_number,
            campaign_id=campaign_id,
            now=now,
            cipher=cipher,
        )
        if talk is None:
            return {"answer": "none", "reason": "no_campaign"}
        if reply.action is ReplyAction.CALL_ME_BACK:
            done = await self._callback(session, talk, callback_at)
        elif reply.action is ReplyAction.FREE_TEXT:
            done = await self._free_text(session, talk)
        elif reply.action is ReplyAction.ASK and reply.ask is not None:
            done = await self._ask(session, talk, reply.ask)
        else:
            return {"answer": "none"}
        await rescore(session, workspace_id, contact.id, now)
        if done is None or not done.contents:
            return {"answer": "none", **(done.note if done else {})}
        await self._queue(session, talk, done)
        return {"answer": done.label, "messages": len(done.contents), **done.note}

    async def talk_for(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        contact: Contact,
        *,
        ref: str,
        received_at: datetime,
        own_number: str | None,
        campaign_id: uuid.UUID | None,
        now: datetime,
        cipher: FieldCipher | None = None,
    ) -> Talk | None:
        """The campaign the person is talking to: the one whose message they answered, else the
        latest they are in."""
        if campaign_id is None:
            campaign_id = await session.scalar(
                select(CampaignContact.campaign_id)
                .where(CampaignContact.contact_id == contact.id)
                .order_by(CampaignContact.updated_at.desc())
                .limit(1)
            )
        if campaign_id is None:
            return None
        version_id = await session.scalar(
            text(
                "SELECT v.id FROM campaign_versions v JOIN campaigns c ON c.id = v.campaign_id "
                "WHERE c.id = :c AND v.version = c.current_version"
            ),
            {"c": campaign_id},
        )
        if version_id is None:
            return None
        _, spec = await load_spec(session, version_id)
        institution = spec.institution_name or (
            await session.scalar(select(Workspace.name).where(Workspace.id == workspace_id)) or "us"
        )
        return Talk(
            workspace_id=workspace_id,
            contact=contact,
            campaign_id=campaign_id,
            campaign_version_id=version_id,
            spec=spec,
            institution=institution,
            profile=await load_profile(session, workspace_id),
            ref=ref,
            received_at=received_at,
            own_number=own_number,
            now=now,
            cipher=cipher,
        )

    async def run_intent(self, session: AsyncSession, talk: Talk, intent: Intent) -> Answer:
        """The rule-based answer to an intent the assistant chose, as if the person had tapped it."""
        answer = await self._ask(session, talk, Ask(intent))
        await rescore(session, talk.workspace_id, talk.contact.id, talk.now)
        return answer

    async def _queue(self, session: AsyncSession, talk: Talk, answer: _Answer) -> None:
        await self.queue(session, talk, answer, key=f"wa-reply:{talk.ref}")

    async def queue(
        self,
        session: AsyncSession,
        talk: Talk,
        answer: Answer,
        *,
        key: str,
        speaker: Literal["assistant", "counsellor"] = "assistant",
    ) -> None:
        """Queue the answer as one whatsapp_reply job and write it to the contact's timeline, where
        the assistant and the voice agent read it back. A counsellor's message is written as theirs."""
        key = key[:200]
        if talk.cipher is not None:
            await record_turn(
                session,
                talk.cipher,
                workspace_id=talk.workspace_id,
                contact_id=talk.contact.id,
                campaign_id=talk.campaign_id,
                channel="whatsapp",
                speaker=speaker,
                kind=contents_kind(answer.contents),
                text=contents_text(answer.contents),
                at=talk.now,
                source_ref=key,
            )
        await session.execute(
            insert(JourneyJob)
            .values(
                workspace_id=talk.workspace_id,
                contact_id=talk.contact.id,
                campaign_id=talk.campaign_id,
                campaign_version_id=talk.campaign_version_id,
                kind="whatsapp_reply",
                step={
                    "label": answer.label,
                    "contents": [c.model_dump(mode="json", exclude_none=True) for c in answer.contents],
                    "in_reply_to": talk.ref,
                    "received_at": talk.received_at.isoformat(),
                    "own_number": talk.own_number,
                },
                idempotency_key=key,
                run_at=talk.now,
            )
            .on_conflict_do_nothing(index_elements=["workspace_id", "idempotency_key"])
        )

    # --- Answers -------------------------------------------------------------------------------

    async def _callback(self, session: AsyncSession, talk: Talk, at: datetime | None) -> _Answer:
        if at is not None:
            body = f"Done! A counsellor from {talk.institution} will call you from {long_time(at)}. 📞"
            return _Answer("call_me_back", [TextReply(body=fit(body, 4096))], {})
        self._task(session, talk, "reply", "Asked for a call back on WhatsApp", REPLY_TASK_DUE)
        body = f"Thank you! A counsellor from {talk.institution} will get back to you soon. 📞"
        return _Answer("call_me_back", [TextReply(body=fit(body, 4096))], {"task": True})

    async def _free_text(self, session: AsyncSession, talk: Talk) -> _Answer | None:
        recent = await session.scalar(
            select(
                exists().where(
                    JourneyJob.contact_id == talk.contact.id,
                    JourneyJob.kind == "whatsapp_reply",
                    JourneyJob.step["label"].astext == "free_text",
                    JourneyJob.run_at > talk.now - ACK_EVERY,
                )
            )
        )
        if recent:
            return None
        return _Answer("free_text", [acknowledgement(talk.institution)], {})

    async def _ask(self, session: AsyncSession, talk: Talk, ask: Ask) -> _Answer:
        intent, inst, profile = ask.intent, talk.institution, talk.profile
        if intent is Intent.MENU:
            visit = await self._upcoming(session, talk)
            return _Answer("menu", [menu(talk.contact.name, inst, has_visit=visit is not None)], {})
        if intent in (Intent.BOOK_VISIT, Intent.RESCHEDULE):
            return await self._offer_times(session, talk, intent)
        if intent is Intent.PICK_SLOT:
            assert ask.slot_id is not None
            slot = await self._open_slot(session, talk, ask.slot_id)
            return _Answer("pick_slot", [how_many(slot) if slot else TIME_GONE], {})
        if intent in (Intent.PICK_PEOPLE, Intent.VISIT_FORM):
            assert ask.slot_id is not None and ask.visitors is not None
            return await self._book(session, talk, ask)
        if intent is Intent.MY_VISIT:
            visit = await self._upcoming(session, talk)
            if visit is None:
                return _Answer("my_visit", [NO_VISIT], {})
            booking, slot = visit
            return _Answer("my_visit", [your_visit(inst, slot, booking.visitors)], {})
        if intent is Intent.CONFIRM_VISIT:
            visit = await self._upcoming(session, talk, for_update=True)
            if visit is None:
                return _Answer("visit_confirm", [NO_VISIT], {})
            if visit[0].confirmed_at is None:
                # "I'll be there": a confirmed visit is far less likely to be missed.
                visit[0].confirmed_at = talk.now
            body = f"Wonderful, see you on {long_time(visit[1].starts_at)}! 👋 Please bring a photo ID."
            return _Answer("visit_confirm", [TextReply(body=body), *directions(inst, profile)], {})
        if intent is Intent.CANCEL_VISIT:
            return await self._cancel(session, talk)
        if intent is Intent.DIRECTIONS:
            found = directions(inst, profile)
            if found:
                return _Answer("directions", found, {})
            self._task(
                session, talk, "reply", "Asked for directions to the campus on WhatsApp", REPLY_TASK_DUE
            )
            text_ = "A counsellor will send you directions shortly. 📍"
            return _Answer("directions", [TextReply(body=text_)], {"task": True})
        if intent is Intent.BROCHURE:
            found = brochure(inst, profile)
            if found:
                return _Answer("brochure", found, {})
            self._task(session, talk, "reply", "Asked for the brochure on WhatsApp", REPLY_TASK_DUE)
            text_ = "A counsellor will send you the brochure shortly. 📘"
            return _Answer("brochure", [TextReply(body=text_)], {"task": True})
        if intent is Intent.COURSES:
            if self._flows and talk.flows:
                return _Answer("courses", [enquiry_form(inst, f"enquiry:{talk.ref}"[:200])], {})
            if profile.website_url:
                link = LinkReply(
                    body=fit(f"Explore every course at {inst} on our website.", 1024),
                    button="Explore courses",
                    url=profile.website_url,
                )
                return _Answer("courses", [link], {})
            body = "Just type the course or class you are interested in, and a counsellor will reply. ✍️"
            return _Answer("courses", [TextReply(body=body)], {})
        if intent is Intent.ENQUIRY_FORM:
            return self._enquiry(session, talk, ask)
        if intent is Intent.NOT_INTERESTED:
            return await self._not_interested(session, talk)
        return await self._feedback(session, talk, intent)

    async def _offer_times(self, session: AsyncSession, talk: Talk, intent: Intent) -> _Answer:
        visit = await self._upcoming(session, talk)
        slots = list(
            await session.scalars(
                select(VisitSlot)
                .where(*self._bookable(talk), VisitSlot.booked < VisitSlot.capacity)
                .order_by(VisitSlot.starts_at)
                .limit(MAX_LISTED_SLOTS)
            )
        )
        if not slots:
            return _Answer(intent.value, [NO_TIMES], {"slots": 0})
        if self._flows and talk.flows and visit is None:
            form = visit_form(talk.institution, slots, f"visit:{talk.ref}"[:200])
            return _Answer(intent.value, [form], {"slots": len(slots)})
        current = visit[1].starts_at if visit is not None else None
        return _Answer(
            intent.value, [times_list(talk.institution, slots, current=current)], {"slots": len(slots)}
        )

    def _bookable(self, talk: Talk) -> tuple[Any, ...]:
        return (
            VisitSlot.status == "open",
            VisitSlot.starts_at >= talk.now + SLOT_LEAD_TIME,
            (VisitSlot.campaign_id.is_(None)) | (VisitSlot.campaign_id == talk.campaign_id),
        )

    async def _open_slot(self, session: AsyncSession, talk: Talk, slot_id: uuid.UUID) -> VisitSlot | None:
        return await session.scalar(
            select(VisitSlot).where(
                VisitSlot.id == slot_id, *self._bookable(talk), VisitSlot.booked < VisitSlot.capacity
            )
        )

    async def _upcoming(
        self, session: AsyncSession, talk: Talk, *, for_update: bool = False
    ) -> tuple[VisitBooking, VisitSlot] | None:
        query = (
            select(VisitBooking, VisitSlot)
            .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
            .where(
                VisitBooking.contact_id == talk.contact.id,
                VisitBooking.status == "booked",
                VisitSlot.starts_at > talk.now,
            )
            .order_by(VisitSlot.starts_at)
            .limit(1)
        )
        if for_update:
            query = query.with_for_update(of=VisitBooking)
        row = (await session.execute(query)).first()
        return (row[0], row[1]) if row else None

    async def _book(self, session: AsyncSession, talk: Talk, ask: Ask) -> _Answer:
        assert ask.slot_id is not None and ask.visitors is not None
        visitors, label = ask.visitors, "book_visit"
        current = await self._upcoming(session, talk, for_update=True)
        # Lock the slots in id order, so two people moving between the same slots cannot deadlock.
        ids = sorted({ask.slot_id, *([current[0].slot_id] if current else [])})
        locked = {
            s.id: s
            for s in await session.scalars(
                select(VisitSlot).where(VisitSlot.id.in_(ids)).order_by(VisitSlot.id).with_for_update()
            )
        }
        slot = locked.get(ask.slot_id)
        if slot is None or not await self._still_bookable(session, talk, slot.id):
            return _Answer(label, [TIME_GONE], {"booked": False})
        booking = current[0] if current else None
        if booking is not None and booking.slot_id == slot.id:
            if visitors - booking.visitors > slot.capacity - slot.booked:
                return _Answer(label, [TIME_GONE], {"booked": False, "reason": "full"})
            slot.booked += visitors - booking.visitors
            booking.visitors = visitors
            return _Answer(label, [booked(talk.institution, slot, visitors, moved=False, reminder=False)], {})
        if visitors > slot.capacity - slot.booked:
            return _Answer(label, [TIME_GONE], {"booked": False, "reason": "full"})
        moved_from = None
        if booking is not None:
            old = locked[booking.slot_id]
            old.booked = max(old.booked - booking.visitors, 0)
            booking.status = "cancelled"
            moved_from = old.starts_at
            await self._retire_visit_steps(session, talk)
        slot.booked += visitors
        new = VisitBooking(
            workspace_id=talk.workspace_id,
            slot_id=slot.id,
            contact_id=talk.contact.id,
            campaign_id=talk.campaign_id,
            call_attempt_id=None,
            visitors=visitors,
        )
        session.add(new)
        await session.flush()
        await self._stop_dialling(session, talk)
        reminder = await self._plan_visit_steps(session, talk, new, slot)
        student = ask.answers.get("student_name") if ask.answers else None
        if moved_from is not None:
            reason = (
                f"Moved their campus visit on WhatsApp to {short_time(slot.starts_at)}, {people(visitors)}"
            )
        else:
            reason = f"Booked a campus visit on WhatsApp: {short_time(slot.starts_at)}, {people(visitors)}"
        if student:
            reason += f" (student: {student})"
        self._task(session, talk, "follow_up", reason, BOOKING_TASK_DUE)
        audit(
            session,
            talk.workspace_id,
            CONVERSATION_ACTOR,
            "visit.moved" if moved_from else "visit.booked",
            target_type="visit_booking",
            target_id=new.id,
            data={"slot_id": str(slot.id), "visitors": visitors, "source": "whatsapp"},
        )
        reply = booked(talk.institution, slot, visitors, moved=moved_from is not None, reminder=reminder)
        return _Answer(label, [reply], {"booked": True, "moved": moved_from is not None})

    async def _still_bookable(self, session: AsyncSession, talk: Talk, slot_id: uuid.UUID) -> bool:
        return bool(
            await session.scalar(select(exists().where(VisitSlot.id == slot_id, *self._bookable(talk))))
        )

    async def _cancel(self, session: AsyncSession, talk: Talk) -> _Answer:
        visit = await self._upcoming(session, talk, for_update=True)
        if visit is None:
            return _Answer("visit_cancel", [NO_VISIT], {})
        booking, _ = visit
        slot = await session.get(VisitSlot, booking.slot_id, with_for_update=True)
        assert slot is not None
        slot.booked = max(slot.booked - booking.visitors, 0)
        booking.status = "cancelled"
        await self._retire_visit_steps(session, talk)
        when = short_time(slot.starts_at)
        self._task(
            session, talk, "follow_up", f"Cancelled their campus visit ({when}) on WhatsApp", REPLY_TASK_DUE
        )
        audit(
            session,
            talk.workspace_id,
            CONVERSATION_ACTOR,
            "visit.cancelled",
            target_type="visit_booking",
            target_id=booking.id,
            data={"slot_id": str(slot.id), "source": "whatsapp"},
        )
        reply = ButtonsReply(
            body=f"Your visit on {long_time(slot.starts_at)} is cancelled. Would you like another time?",
            buttons=(_button(Intent.BOOK_VISIT, "Pick a new time"), CALL_ME),
        )
        return _Answer("visit_cancel", [reply], {"cancelled": True})

    def _enquiry(self, session: AsyncSession, talk: Talk, ask: Ask) -> _Answer:
        from reachloop.channels.library import message_library

        flow = message_library().flow("course_enquiry")
        answers = dict(ask.answers)
        qualification = flow.label("qualification", answers.get("qualification", "")) if flow else ""
        call_time = flow.label("call_time", answers.get("call_time", "")) if flow else ""
        parts = [
            f"Course enquiry on WhatsApp: {answers.get('course') or 'not given'}",
            qualification and f"now in {qualification}",
            call_time and f"call in the {call_time.lower()}",
            answers.get("question") and f"asks: {answers['question']}",
        ]
        self._task(session, talk, "reply", "; ".join(p for p in parts if p), REPLY_TASK_DUE)
        when = f" in the {call_time.lower()}" if call_time else " soon"
        body = f"Thank you! A counsellor from {talk.institution} will call you{when}. 📞"
        return _Answer("course_enquiry", [TextReply(body=fit(body, 4096))], {"task": True})

    async def _not_interested(self, session: AsyncSession, talk: Talk) -> _Answer:
        await session.execute(
            update(CampaignContact)
            .where(CampaignContact.contact_id == talk.contact.id, CampaignContact.status == "pending")
            .values(status="done", next_eligible_at=None)
        )
        # A planned retry or recall would put the contact back in the queue.
        await self._retire_steps(session, talk, JourneyJob.step["action"].astext.in_(_CALL_ACTIONS))
        audit(
            session,
            talk.workspace_id,
            CONVERSATION_ACTOR,
            "contact.not_interested",
            target_type="contact",
            target_id=talk.contact.id,
            data={"source": "whatsapp"},
        )
        body = (
            "Thank you for letting us know 🙏 We won't call you about admissions again. "
            "If you change your mind, just say hi. Reply STOP to stop all messages."
        )
        return _Answer("not_interested", [TextReply(body=body)], {"stopped_calls": True})

    async def _feedback(self, session: AsyncSession, talk: Talk, intent: Intent) -> _Answer:
        visited = await session.scalar(
            select(VisitBooking)
            .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
            .where(
                VisitBooking.contact_id == talk.contact.id,
                VisitBooking.status.in_(("booked", "attended")),
                VisitSlot.starts_at <= talk.now,
            )
            .order_by(VisitSlot.starts_at.desc())
            .limit(1)
            .with_for_update(of=VisitBooking)
        )
        if visited is not None:
            visited.feedback = FEEDBACK_RATING[intent]
        if intent is Intent.FEEDBACK_GREAT:
            self._task(
                session,
                talk,
                "follow_up",
                "Loved the campus visit: ready to talk about applying",
                REPLY_TASK_DUE,
            )
            reply: SessionContent = ButtonsReply(
                body="Wonderful, thank you! 😊 Ready for the next step? A counsellor can help you apply.",
                buttons=(COUNSELLOR, BROCHURE),
            )
        elif intent is Intent.FEEDBACK_OKAY:
            reply = ButtonsReply(
                body="Thank you for the feedback! Is there anything we can help you with?",
                buttons=(COUNSELLOR, MENU),
            )
        else:
            self._task(
                session,
                talk,
                "reply",
                "Visit feedback: not for us. Ask what we could do better",
                REPLY_TASK_DUE,
            )
            reply = TextReply(
                body="Sorry to hear that. A counsellor will get in touch to hear how we can do better. 🙏"
            )
        return _Answer(intent.value, [reply], {})

    # --- Effects -------------------------------------------------------------------------------

    def _task(self, session: AsyncSession, talk: Talk, kind: str, reason: str, due: timedelta) -> None:
        session.add(
            Task(
                workspace_id=talk.workspace_id,
                contact_id=talk.contact.id,
                campaign_id=talk.campaign_id,
                kind=kind,
                reason=reason[:200],
                due_at=talk.now + due,
                created_at=talk.now,
            )
        )

    async def _stop_dialling(self, session: AsyncSession, talk: Talk) -> None:
        """A booked visit ends the calls: a counsellor takes it from here."""
        await session.execute(
            update(CampaignContact)
            .where(
                CampaignContact.contact_id == talk.contact.id,
                CampaignContact.campaign_id == talk.campaign_id,
                CampaignContact.status == "pending",
            )
            .values(status="done", next_eligible_at=None)
        )

    async def _retire_steps(self, session: AsyncSession, talk: Talk, *where: Any) -> None:
        await session.execute(
            update(JourneyJob)
            .where(
                JourneyJob.contact_id == talk.contact.id,
                JourneyJob.kind == "playbook_step",
                JourneyJob.status == "scheduled",
                *where,
            )
            .values(status="skipped", finished_at=talk.now, result={"skipped": "changed_on_whatsapp"})
        )

    async def _retire_visit_steps(self, session: AsyncSession, talk: Talk) -> None:
        """Reminders and other steps timed from a visit that has just moved or been cancelled."""
        await self._retire_steps(session, talk, JourneyJob.step["anchor"].astext == Anchor.VISIT_SLOT.value)

    async def _plan_visit_steps(
        self, session: AsyncSession, talk: Talk, booking: VisitBooking, slot: VisitSlot
    ) -> bool:
        """The playbook's messages timed from a visit (the reminder, say), for a WhatsApp booking.
        Returns whether a reminder before the visit was planned."""
        planned: dict[tuple[str, int], None] = {}
        for rule in talk.spec.playbook:
            for step in rule.steps:
                if step.action is PlaybookAction.SEND_WHATSAPP and step.anchor is Anchor.VISIT_SLOT:
                    assert step.template is not None
                    planned.setdefault((step.template, step.offset_minutes), None)
        before = False
        for index, (template, offset) in enumerate(planned):
            run_at = slot.starts_at + timedelta(minutes=offset)
            if run_at <= talk.now:
                continue
            before = before or offset < 0
            await session.execute(
                insert(JourneyJob)
                .values(
                    workspace_id=talk.workspace_id,
                    contact_id=talk.contact.id,
                    campaign_id=talk.campaign_id,
                    campaign_version_id=talk.campaign_version_id,
                    kind="playbook_step",
                    step={
                        "trigger": "whatsapp_booking",
                        "sub_label": None,
                        "index": index,
                        "action": PlaybookAction.SEND_WHATSAPP.value,
                        "template": template,
                        "anchor": Anchor.VISIT_SLOT.value,
                        "task_due_at": None,
                        "booking_id": str(booking.id),
                        "fields": {"visit_slot": slot.starts_at.isoformat()},
                    },
                    idempotency_key=f"wa-booking:{booking.id}:{index}",
                    run_at=run_at,
                )
                .on_conflict_do_nothing(index_elements=["workspace_id", "idempotency_key"])
            )
        return before


# What each button does, in words a workspace reads next to its templates.
WHAT_HAPPENS = {
    Intent.BOOK_VISIT.value: "Shows the open visit times; two more taps book the visit",
    Intent.RESCHEDULE.value: "Shows the open visit times and moves the booking",
    Intent.CONFIRM_VISIT.value: "Thanks them and sends the campus location",
    Intent.CANCEL_VISIT.value: "Cancels the visit, frees the places and tells a counsellor",
    Intent.DIRECTIONS.value: "Sends the campus location as a map pin",
    Intent.BROCHURE.value: "Sends your brochure, or a link to your website",
    Intent.COURSES.value: "Opens the course enquiry form, or links to your website",
    Intent.NOT_INTERESTED.value: "Stops further calls and thanks them",
    Intent.FEEDBACK_GREAT.value: "Asks a counsellor to talk to them about applying",
    Intent.FEEDBACK_OKAY.value: "Offers a counsellor or the main menu",
    Intent.FEEDBACK_POOR.value: "Asks a counsellor to find out what went wrong",
    Intent.MENU.value: "Opens the main menu",
    "call_me_back": "Books a call back at the next calling time",
    "stop": "Stops all messages and calls to the number",
}


_CALL_ACTIONS = (PlaybookAction.RETRY_CALL.value, PlaybookAction.RECALL.value)
