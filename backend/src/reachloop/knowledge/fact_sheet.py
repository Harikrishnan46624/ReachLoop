"""The fact sheet: the approved facts the agent quotes, and the knowledge pack built from them.

A model extracts candidate facts from the institution's documents. Each fact names its source
passage, and a fact whose figures do not all appear in that passage is dropped, so the sheet the
institution reviews contains no invented number. The institution edits and approves the sheet;
only an approved sheet reaches a campaign.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field

from reachloop.domain.grounding import ALWAYS_ALLOWED, figures, source_figures
from reachloop.llm.gateway import ModelGateway, estimate_tokens
from reachloop.llm.types import Attribution, ChatMessage, JsonSchemaFormat, ModelCall, ModelError
from reachloop.observability import tracing
from reachloop.prompts import Prompt

PURPOSE = "fact_sheet"
SCHEMA_NAME = "fact_sheet"
MAX_FACTS_PER_REQUEST = 60
MAX_FACTS = 200
BATCH_INPUT_TOKENS = 24_000  # passages per request, well inside the route's input budget

CATEGORIES = (
    "fees",
    "payment",
    "admissions",
    "deadlines",
    "programmes",
    "transport",
    "scholarships",
    "facilities",
    "timings",
    "contacts",
    "other",
)

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["facts"],
    "properties": {
        "facts": {
            "type": "array",
            "maxItems": MAX_FACTS_PER_REQUEST,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["category", "topic", "statement", "source"],
                "properties": {
                    "category": {"enum": list(CATEGORIES)},
                    "topic": {"type": "string", "minLength": 1, "maxLength": 120},
                    "statement": {"type": "string", "minLength": 1, "maxLength": 400},
                    "source": {"type": "integer", "minimum": 1},
                },
            },
        }
    },
}


class Fact(BaseModel):
    """One approved fact. Edited by people, so it is validated like any API input."""

    model_config = ConfigDict(extra="forbid")

    category: str = Field(pattern="^(" + "|".join(CATEGORIES) + ")$")
    topic: str = Field(min_length=1, max_length=120)
    statement: str = Field(min_length=1, max_length=400)
    source_chunk_id: uuid.UUID | None = None
    source: str | None = Field(None, max_length=300)  # "fees.pdf, Page 2"


class FactSheet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facts: list[Fact] = Field(default_factory=list, max_length=MAX_FACTS)


@dataclass(frozen=True)
class SourcePassage:
    chunk_id: uuid.UUID
    document: str
    section: str | None
    content: str

    @property
    def label(self) -> str:
        return f"{self.document}, {self.section}" if self.section else self.document


@dataclass
class Extraction:
    sheet: FactSheet
    dropped: list[dict[str, Any]] = field(default_factory=list)
    calls: list[ModelCall] = field(default_factory=list)
    prompt_ref: str = ""
    model: str | None = None

    def record(self) -> dict[str, Any]:
        return {
            "prompt": self.prompt_ref,
            "model": self.model,
            "dropped": self.dropped,
            "input_tokens": sum(c.usage.input_tokens for c in self.calls),
            "output_tokens": sum(c.usage.output_tokens for c in self.calls),
            "cost_inr": str(sum((c.cost_inr for c in self.calls), 0)),
        }


def batches(passages: Sequence[SourcePassage], budget: int = BATCH_INPUT_TOKENS) -> list[list[SourcePassage]]:
    result: list[list[SourcePassage]] = [[]]
    used = 0
    for passage in passages:
        size = estimate_tokens(passage.content) + 20
        if result[-1] and used + size > budget:
            result.append([])
            used = 0
        result[-1].append(passage)
        used += size
    return [batch for batch in result if batch]


def check_fact(raw: dict[str, Any], passages: Sequence[SourcePassage]) -> tuple[Fact | None, str | None]:
    """A fact survives only if its source exists and holds every figure the statement states."""
    index = raw["source"]
    if not 1 <= index <= len(passages):
        return None, f"source {index} does not exist"
    passage = passages[index - 1]
    missing = figures(raw["statement"]) - source_figures(passage.content) - ALWAYS_ALLOWED
    if missing:
        listed = ", ".join(sorted(f"{value:f}" for value in missing))
        return None, f"figures not in the source passage: {listed}"
    return (
        Fact(
            category=raw["category"],
            topic=raw["topic"].strip(),
            statement=raw["statement"].strip(),
            source_chunk_id=passage.chunk_id,
            source=passage.label[:300],
        ),
        None,
    )


class FactSheetExtractor:
    def __init__(self, gateway: ModelGateway, prompt: Prompt) -> None:
        self._gateway = gateway
        self.prompt = prompt
        self._validator = Draft202012Validator(RESPONSE_SCHEMA)

    async def extract(
        self, institution_name: str, passages: Sequence[SourcePassage], attribution: Attribution
    ) -> Extraction:
        with tracing.observe(
            "extract-fact-sheet",
            as_type="chain",
            input=tracing.content({"institution": institution_name, "passages": len(passages)}),
            version=self.prompt.ref,
            metadata={
                "prompt": self.prompt.ref,
                "knowledge_set_id": str(attribution.source_id) if attribution.source_id else None,
                "passages": len(passages),
            },
        ) as step:
            extraction = await self._extract(institution_name, passages, attribution)
            step.update(
                output={"facts": len(extraction.sheet.facts), "dropped": len(extraction.dropped)},
                metadata={"model": extraction.model, "requests": len(extraction.calls)},
            )
            return extraction

    async def _extract(
        self, institution_name: str, passages: Sequence[SourcePassage], attribution: Attribution
    ) -> Extraction:
        extraction = Extraction(FactSheet(), prompt_ref=self.prompt.ref)
        seen: set[tuple[str, str]] = set()
        for batch in batches(passages):
            try:
                raw_facts = await self._ask(institution_name, batch, attribution, extraction)
            except ModelError as exc:
                exc.calls = tuple(extraction.calls)  # earlier batches' calls too, so all are paid for
                raise
            for raw in raw_facts:
                fact, reason = check_fact(raw, batch)
                if fact is None:
                    extraction.dropped.append({"topic": raw.get("topic"), "reason": reason})
                    continue
                key = (fact.category, fact.statement.casefold())
                if key not in seen and len(extraction.sheet.facts) < MAX_FACTS:
                    seen.add(key)
                    extraction.sheet.facts.append(fact)
        return extraction

    async def _ask(
        self,
        institution_name: str,
        batch: Sequence[SourcePassage],
        attribution: Attribution,
        extraction: Extraction,
    ) -> list[dict[str, Any]]:
        listing = "\n\n".join(
            f"[{number}] ({passage.label})\n{passage.content}" for number, passage in enumerate(batch, 1)
        )
        messages: list[ChatMessage] = self.prompt.render(
            institution_name=institution_name or "the institution",
            categories=", ".join(CATEGORIES),
            max_facts=str(MAX_FACTS_PER_REQUEST),
            passages=listing,
        )
        response_format = JsonSchemaFormat(SCHEMA_NAME, RESPONSE_SCHEMA)
        for round_number in (1, 2):
            try:
                result = await self._gateway.structured(PURPOSE, messages, response_format, attribution)
            except ModelError as exc:
                extraction.calls.extend(exc.calls)
                raise
            extraction.calls.extend(result.calls)
            extraction.model = result.model
            errors = [
                f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}"
                for e in self._validator.iter_errors(result.data)
            ]
            if not errors:
                return list(result.data["facts"])
            if round_number == 1:
                messages = [
                    *messages,
                    ChatMessage("assistant", json.dumps(result.data, ensure_ascii=False)),
                    self.prompt.render_repair(errors[:10]),
                ]
        extraction.dropped.append(
            {"topic": None, "reason": "the model's answer did not fit the schema twice"}
        )
        return []


def render_pack(sheet: FactSheet, *, max_tokens: int) -> str:
    """The knowledge pack in the agent's prompt: facts grouped by category, within the budget."""
    lines: list[str] = []
    for category in CATEGORIES:
        facts = [f for f in sheet.facts if f.category == category]
        if not facts:
            continue
        candidate = [*lines, f"{category.title()}:", *(f"- {f.topic}: {f.statement}" for f in facts)]
        if estimate_tokens("\n".join(candidate)) > max_tokens:
            for fact in facts:  # add what still fits from this category, then stop
                line = f"- {fact.topic}: {fact.statement}"
                header = [] if f"{category.title()}:" in lines else [f"{category.title()}:"]
                if estimate_tokens("\n".join([*lines, *header, line])) > max_tokens:
                    return "\n".join(lines)
                lines.extend([*header, line])
            return "\n".join(lines)
        lines = candidate
    return "\n".join(lines)
