"""The voice agent: one LiveKit job per outbound call.

    python -m reachloop.agent.livekit_worker start      (needs the "agent" extra)

The dialler dispatches a job with the attempt id, a token for that attempt and the agent API's
URL in its metadata. The job

1. fetches its context (instructions, opening line, voices, tools, limits) from the agent API;
2. starts the session, enters answering-machine detection and places the SIP call;
3. on a person, speaks the approved disclosure line verbatim, then converses. Every tool call
   goes to the agent API, which validates and records it. Each sentence the model writes is
   checked before it is spoken: a figure that is not in the knowledge pack, the call context or
   a tool result is replaced with "a counsellor will confirm";
4. wraps up at the soft limit, says goodbye and hangs up at the hard limit;
5. reports one result with the transcript, the tool log, latency and usage. Every result carries
   usage, an unanswered dial too: the session and the SIP leg cost money while it rings.

It holds no database credentials and no other call's data. It needs LIVEKIT_URL, LIVEKIT_API_KEY,
LIVEKIT_API_SECRET and SARVAM_API_KEY (REACHLOOP_SARVAM_API_KEY also works), from the environment
or a .env file (see reachloop.config.ENV_FILES).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from collections.abc import AsyncIterable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from google.protobuf.duration_pb2 import Duration
from livekit import api
from livekit.agents import (
    AMD,
    Agent,
    AgentServer,
    AgentSession,
    JobContext,
    ModelSettings,
    RunContext,
    StopResponse,
    cli,
    function_tool,
    llm,
    room_io,
)
from livekit.plugins import sarvam

from reachloop.agent.behaviour import (
    MACHINE_CATEGORIES,
    StreamingGrounder,
    TranscriptRecorder,
    conversation_outcome,
    usage_report,
)
from reachloop.agent.client import ControlPlane, ControlPlaneError
from reachloop.agent.contract import AgentContext, CallResult, ToolSpec, UsageReport
from reachloop.config import export_vendor_env
from reachloop.domain.calls.results import SystemOutcome, system_outcome_for_sip
from reachloop.domain.calls.transcript import Speaker
from reachloop.domain.grounding import allowed_figures
from reachloop.domain.languages import Language

logger = logging.getLogger("reachloop.agent")

CALLEE = "callee"
WRAP_UP = (
    "Time is nearly up. In one or two short sentences, confirm the next step, say a counsellor will "
    "follow up on anything open, say goodbye, then call end_call."
)
# Tool results with times or counts the agent may repeat aloud.
_SPOKEN_RESULTS = frozenset({"list_visit_slots", "book_visit", "schedule_callback"})


def _now() -> datetime:
    return datetime.now(UTC)


class OutboundAgent(Agent):
    def __init__(self, call: OutboundCall) -> None:
        super().__init__(
            instructions=call.context.instructions,
            tools=[call.make_tool(spec) for spec in call.context.tools],
        )
        self._call = call

    async def llm_node(
        self, chat_ctx: llm.ChatContext, tools: list[llm.Tool], model_settings: ModelSettings
    ) -> AsyncIterable[llm.ChatChunk | str]:
        """The model's reply, held back a sentence at a time so each one is checked before TTS."""
        grounder = self._call.grounder
        async for chunk in Agent.default.llm_node(self, chat_ctx, tools, model_settings):
            if isinstance(chunk, str):
                for sentence in grounder.feed(chunk):
                    yield sentence
                continue
            if not isinstance(chunk, llm.ChatChunk):
                yield chunk
                continue
            delta = chunk.delta
            if delta is not None and delta.content:
                for sentence in grounder.feed(delta.content):
                    yield sentence
            if delta is not None and delta.tool_calls:
                yield llm.ChatChunk(
                    id=chunk.id,
                    delta=llm.ChoiceDelta(role="assistant", tool_calls=delta.tool_calls),
                    usage=chunk.usage,
                )
            elif chunk.usage is not None:
                yield llm.ChatChunk(id=chunk.id, delta=None, usage=chunk.usage)
        for sentence in grounder.flush():
            yield sentence


class OutboundCall:
    def __init__(self, ctx: JobContext, plane: ControlPlane) -> None:
        self.ctx = ctx
        self.plane = plane
        self.context: AgentContext
        self.session: AgentSession
        self.grounder: StreamingGrounder
        self.recorder: TranscriptRecorder
        self.language: str = ""
        self.answered_at: datetime | None = None
        self.amd_result: str | None = None
        self.latencies: list[float] = []
        # Monotonic clock readings for the usage report: the agent's time in the room, and the SIP
        # leg's time from the first dial.
        self._session_started: float | None = None
        self._dial_started: float | None = None
        self._stt: Any = None
        self._tts: Any = None
        self._finished = asyncio.Event()
        self._timers: list[asyncio.Task[None]] = []
        self._result_sent = False
        self._opening_recorded = False

    # --- Set-up --------------------------------------------------------------------------------

    def _models(self) -> tuple[Any, Any, Any]:
        c = self.context
        voice = c.voices[c.opening_language]
        self._stt = sarvam.STTRealtime(
            language=c.opening_language,
            model=c.stt.model,
            stream_type=c.stt.stream_type,
            mode=c.stt.mode,
            sample_rate=c.stt.sample_rate,
            keyterms=c.stt.keyterms or None,
            vad_min_silence_ms=c.stt.vad_min_silence_ms,
        )
        model = sarvam.LLM(
            model=c.llm.model,
            temperature=c.llm.temperature,
            max_tokens=c.llm.max_output_tokens,
            timeout=httpx.Timeout(c.llm.request_timeout_seconds, connect=2.0),
        )
        self._tts = sarvam.TTS(
            target_language_code=voice.language, model=voice.model, speaker=voice.speaker, pace=voice.pace
        )
        return self._stt, model, self._tts

    def make_tool(self, spec: ToolSpec) -> Any:
        async def handler(raw_arguments: dict[str, object], context: RunContext) -> dict[str, Any]:
            return await self.run_tool(spec.name, dict(raw_arguments))

        return function_tool(
            handler,
            raw_schema={"name": spec.name, "description": spec.description, "parameters": spec.parameters},
        )

    async def run(self) -> None:
        try:
            self.context = await self.plane.context()
        except ControlPlaneError as exc:
            logger.error("no context for attempt %s: %s", self.plane.attempt_id, exc)
            await self._report(CallResult(system_outcome=SystemOutcome.PLATFORM_FAILURE, ended_at=_now()))
            return
        c = self.context
        self.language = c.opening_language
        self.grounder = StreamingGrounder(allowed_figures(c.grounding_sources), Language(c.opening_language))
        self.recorder = TranscriptRecorder(c.attempt_id, _now(), c.opening_language)

        await self.ctx.connect()
        self._session_started = time.monotonic()
        stt, model, tts = self._models()
        limits = c.limits
        self.session = AgentSession(
            stt=stt,
            llm=model,
            tts=tts,
            turn_handling={
                "turn_detection": "stt",
                "endpointing": {
                    "min_delay": limits.endpointing_min_delay,
                    "max_delay": limits.endpointing_max_delay,
                },
                "interruption": {
                    "resume_false_interruption": True,
                    "false_interruption_timeout": limits.false_interruption_timeout,
                },
                "user_turn_limit": {"max_duration": limits.user_turn_limit_seconds},
            },
            max_tool_steps=limits.max_tool_steps,
            user_away_timeout=20.0,
        )
        self.session.on("conversation_item_added", self._on_item)
        self.session.on("close", lambda _: self._finish_soon("session_closed"))
        self.ctx.room.on("participant_disconnected", self._on_disconnect)

        await self.session.start(
            OutboundAgent(self),
            room=self.ctx.room,
            room_options=room_io.RoomOptions(participant_identity=CALLEE, delete_room_on_close=True),
        )
        async with AMD(
            self.session,
            llm=None,
            stt=None,
            participant_identity=CALLEE,
            opening_text=c.opening_text,
            voicemail_instructions=None,  # never leave a message: hang up on a machine
            screening_instructions=None,
            ivr_instructions=None,
        ) as amd:
            if not await self._dial():
                return
            self.answered_at = _now()
            self._start_timers()
            detection = await amd.execute()
        category = getattr(detection.category, "value", str(detection.category))
        self.amd_result = category
        if category in MACHINE_CATEGORIES:
            await self.finish("machine")
            return
        if not self._opening_recorded:
            self._opening_recorded = True
            self.recorder.turns.insert(0, self._opening_turn())
        await self._finished.wait()

    def _opening_turn(self) -> Any:
        before = len(self.recorder.turns)
        self.recorder.turn(Speaker.AGENT, self.context.opening_text, language=self.context.opening_language)
        return self.recorder.turns.pop(before)

    async def _dial(self) -> bool:
        c = self.context
        if not c.sip_trunk_ids:
            logger.error("no SIP trunk configured")
            await self._report(
                CallResult(
                    system_outcome=SystemOutcome.PLATFORM_FAILURE, ended_at=_now(), usage=self._usage()
                )
            )
            return False
        last_status = 0
        self._dial_started = time.monotonic()
        for trunk in c.sip_trunk_ids[:2]:  # the primary trunk, then the fallback on a trunk failure
            try:
                await self.ctx.api.sip.create_sip_participant(
                    api.CreateSIPParticipantRequest(
                        room_name=self.ctx.room.name,
                        sip_trunk_id=trunk,
                        sip_call_to=c.call_to,
                        sip_number=c.caller_number or "",
                        participant_identity=CALLEE,
                        wait_until_answered=True,
                        krisp_enabled=True,
                        ringing_timeout=Duration(seconds=c.limits.ringing_timeout_seconds),
                        max_call_duration=Duration(seconds=c.limits.hard_stop_seconds + 60),
                    )
                )
                return True
            except api.TwirpError as exc:
                last_status = int((exc.metadata or {}).get("sip_status_code", 0) or 0)
                logger.info("dial failed on trunk %s: SIP %s", trunk, last_status)
                if system_outcome_for_sip(last_status) is not SystemOutcome.TRUNK_FAILURE:
                    break
        outcome = system_outcome_for_sip(last_status) if last_status else SystemOutcome.PLATFORM_FAILURE
        await self._report(
            CallResult(
                system_outcome=outcome,
                ended_at=_now(),
                sip_status=last_status or None,
                usage=self._usage(),
            )
        )
        self.ctx.shutdown("dial failed")
        return False

    # --- During the call ----------------------------------------------------------------------

    def _start_timers(self) -> None:
        limits = self.context.limits

        async def wrap_up() -> None:
            await asyncio.sleep(limits.soft_wrap_seconds)
            self.session.generate_reply(instructions=WRAP_UP)

        async def hard_stop() -> None:
            await asyncio.sleep(limits.hard_stop_seconds)
            self.session.interrupt()
            farewell = self.context.farewell.get(self.language) or next(
                iter(self.context.farewell.values()), ""
            )
            if farewell:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(
                        self.session.say(farewell, allow_interruptions=False).wait_for_playout(), 15
                    )
            await self.finish("hard_stop")

        self._timers = [asyncio.create_task(wrap_up()), asyncio.create_task(hard_stop())]

    def _on_item(self, event: Any) -> None:
        item = event.item
        if not isinstance(item, llm.ChatMessage) or item.role not in ("user", "assistant"):
            return
        speaker = Speaker.CALLER if item.role == "user" else Speaker.AGENT
        text = (item.text_content or "").strip()
        if speaker is Speaker.AGENT and text == self.context.opening_text.strip():
            if self._opening_recorded:
                return
            self._opening_recorded = True
        self.recorder.turn(
            speaker, item.text_content or "", language=self.language, interrupted=item.interrupted
        )
        metrics = item.metrics or {}
        latency = metrics.get("e2e_latency") if isinstance(metrics, dict) else None
        if isinstance(latency, int | float):
            self.latencies.append(float(latency))

    def _on_disconnect(self, participant: Any) -> None:
        if getattr(participant, "identity", None) == CALLEE:
            self._finish_soon("caller_hung_up")

    def _finish_soon(self, reason: str) -> None:
        if not self._finished.is_set():
            asyncio.create_task(self.finish(reason))

    async def run_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        at = _now()
        response = await self.plane.tool(name, arguments)
        self.recorder.tool(
            name, arguments, ok=response.ok, result=response.result, error=response.error, at=at
        )
        if response.ok and response.result is not None:
            if name == "lookup_knowledge":
                self.grounder.extend([str(p.get("text", "")) for p in response.result.get("passages", [])])
            elif name in _SPOKEN_RESULTS:
                self.grounder.extend([json.dumps(response.result, ensure_ascii=False)])
            elif name == "switch_language":
                self._switch_language(str(response.result["language"]))
            elif name == "end_call":
                asyncio.create_task(self._end_after_speech())
                raise StopResponse()
        return response.for_model()

    def _switch_language(self, language: str) -> None:
        voice = self.context.voices.get(language)
        if voice is None:
            return
        self.language = language
        self.grounder.language = Language(language)
        self._tts.update_options(
            target_language_code=voice.language, model=voice.model, speaker=voice.speaker, pace=voice.pace
        )
        self._stt.update_options(language=language)

    async def _end_after_speech(self) -> None:
        speech = self.session.current_speech
        if speech is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(speech.wait_for_playout(), 15)
        await self.finish("end_call")

    # --- The end ------------------------------------------------------------------------------

    def _usage(self) -> UsageReport:
        """What this dial used: model usage summed by the session, and time measured here."""
        now = time.monotonic()
        model_usage: list[Any] = []
        with contextlib.suppress(Exception):
            model_usage = list(self.session.usage.model_usage)
        return usage_report(
            model_usage,
            session_seconds=now - self._session_started if self._session_started is not None else 0,
            sip_seconds=now - self._dial_started if self._dial_started is not None else 0,
        )

    def _latency(self) -> dict[str, Any] | None:
        if not self.latencies:
            return None
        ordered = sorted(self.latencies)
        return {
            "turns": len(ordered),
            "p50_ms": int(ordered[len(ordered) // 2] * 1000),
            "p95_ms": int(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))] * 1000),
        }

    async def finish(self, reason: str) -> None:
        if self._finished.is_set():
            return
        self._finished.set()
        for timer in self._timers:
            timer.cancel()
        ended = _now()
        if self.amd_result in MACHINE_CATEGORIES:
            result = CallResult(
                system_outcome=SystemOutcome.VOICEMAIL,
                ended_at=ended,
                answered_at=self.answered_at,
                amd_result=self.amd_result,
                usage=self._usage(),
            )
        else:
            outcome, callback_at = conversation_outcome(self.recorder.tool_calls)
            result = CallResult(
                system_outcome=outcome,
                ended_at=ended,
                answered_at=self.answered_at,
                amd_result=self.amd_result,
                transcript=self.recorder.build(ended_at=ended, end_reason=reason),
                callback_at=callback_at,
                turn_latency=self._latency(),
                usage=self._usage(),
            )
        if self.grounder.replaced:
            logger.warning("replaced %d sentences with unsupported figures", len(self.grounder.replaced))
        await self._report(result)
        with contextlib.suppress(Exception):
            await self.ctx.delete_room()
        self.ctx.shutdown(reason)

    async def _report(self, result: CallResult) -> None:
        if self._result_sent:
            return
        self._result_sent = True
        await self.plane.report(result)


# --- Worker -------------------------------------------------------------------------------------

export_vendor_env()  # before the agent name below is read, and before the SDKs look for keys
server = AgentServer()


# The agent job needs no ReachLoop secrets, so its name comes straight from the environment.
@server.rtc_session(agent_name=os.environ.get("REACHLOOP_AGENT_NAME", "reachloop-outbound"))
async def entrypoint(ctx: JobContext) -> None:
    metadata = json.loads(ctx.job.metadata or "{}")
    plane = ControlPlane(metadata["api_url"], metadata["token"], UUID(metadata["attempt_id"]))
    try:
        await OutboundCall(ctx, plane).run()
    finally:
        await plane.aclose()


def main() -> None:
    cli.run_app(server)


if __name__ == "__main__":
    main()
