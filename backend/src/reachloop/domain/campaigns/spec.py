"""The five parts of a campaign as one validated document.

A campaign draft holds a CampaignSpec. Publishing freezes a copy as an immutable campaign
version that every call references. This module enforces structure: a spec that loads is
internally consistent. Whether a spec is ready to go live (caller IDs declared, knowledge
approved, templates approved) depends on data outside it and is checked in publish_checks.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, model_validator

from reachloop.domain.compliance.calling_rules import CallingRules
from reachloop.domain.compliance.rules import CampaignType, Sector
from reachloop.domain.languages import Language

Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
ShortText = Annotated[str, Field(min_length=1, max_length=200)]
LongText = Annotated[str, Field(min_length=1, max_length=2000)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- 1. Contacts -----------------------------------------------------------------------------


class FieldType(StrEnum):
    STRING = "string"
    PHONE = "phone"
    DATE = "date"
    INTEGER = "integer"
    LANGUAGE = "language"
    BOOLEAN = "boolean"


# Fields with a fixed meaning: the importer and the dialler read them by key.
CORE_FIELDS: dict[str, FieldType] = {
    "phone": FieldType.PHONE,
    "contact_name": FieldType.STRING,
    "enquiry_date": FieldType.DATE,
    "enquiry_source": FieldType.STRING,
    "preferred_language": FieldType.LANGUAGE,
    # Yes in this column is recorded as WhatsApp opt-in, with the import row as proof.
    "whatsapp_opt_in": FieldType.BOOLEAN,
}
# Only the number is needed for every row. A contact without a name gets the opening line
# written for that case; one without an enquiry date has no enquiry proof, so a promotional
# campaign does not call it until consent is recorded (compliance.eligibility).
MANDATORY_FIELDS = ("phone",)


class ContactField(_Model):
    key: Key
    label: ShortText
    type: FieldType = FieldType.STRING
    required: bool = False
    synonyms: tuple[str, ...] = ()
    # Data minimisation: only fields marked here reach the agent's prompt.
    in_prompt: bool = False


class Audience(_Model):
    """Who the call is about, so the agent speaks only to a parent when the subject is a minor."""

    subject_minor_default: bool = False
    grade_field: Key | None = None
    dob_field: Key | None = None
    # The field naming the person the call is about (the student), for the opening line.
    subject_name_field: Key | None = None


# --- 2. Goal and script ----------------------------------------------------------------------


class Goal(_Model):
    description: LongText
    success_definition: LongText


class Persona(_Model):
    name: ShortText
    default_language: Language
    languages: tuple[Language, ...] = Field(min_length=1, max_length=5)
    voices: dict[Language, ShortText]

    @model_validator(mode="after")
    def _check(self) -> Persona:
        if len(set(self.languages)) != len(self.languages):
            raise ValueError("persona languages repeat")
        if self.default_language not in self.languages:
            raise ValueError("the default language must be one of the persona's languages")
        missing = [lang.value for lang in self.languages if lang not in self.voices]
        if missing:
            raise ValueError(f"no voice set for {', '.join(missing)}")
        return self


DISCLOSURE_PLACEHOLDERS = frozenset({"persona_name", "institution_name", "contact_name", "subject_name"})
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


class Disclosure(_Model):
    """The fixed, approved opening line per language. It is spoken verbatim, never generated."""

    opening: dict[Language, LongText]
    # Spoken instead of `opening` when the contact's name is not known, so it cannot use
    # {contact_name}. Needed for every language when the contact name is not a required field.
    opening_without_contact_name: dict[Language, LongText] = {}

    @model_validator(mode="after")
    def _check(self) -> Disclosure:
        for language, line in self.opening.items():
            unknown = set(_PLACEHOLDER.findall(line)) - DISCLOSURE_PLACEHOLDERS
            if unknown:
                raise ValueError(f"{language.value} opening uses unknown placeholders {sorted(unknown)}")
        for language, line in self.opening_without_contact_name.items():
            used = set(_PLACEHOLDER.findall(line))
            unknown = used - DISCLOSURE_PLACEHOLDERS
            if unknown:
                raise ValueError(
                    f"{language.value} opening without a contact name uses unknown placeholders "
                    f"{sorted(unknown)}"
                )
            if "contact_name" in used:
                raise ValueError(f"{language.value} opening without a contact name uses {{contact_name}}")
        return self

    def uses_subject_name_without_contact(self) -> bool:
        return any("{subject_name}" in line for line in self.opening_without_contact_name.values())


class Script(_Model):
    questions: tuple[LongText, ...] = ()
    guardrails: tuple[LongText, ...] = ()


# --- 3. Knowledge and tools ------------------------------------------------------------------


class Knowledge(_Model):
    knowledge_set_id: UUID | None = None
    max_pack_tokens: int = Field(6000, ge=500, le=6000)


class ToolName(StrEnum):
    LOOKUP_KNOWLEDGE = "lookup_knowledge"
    LIST_VISIT_SLOTS = "list_visit_slots"
    BOOK_VISIT = "book_visit"
    SCHEDULE_CALLBACK = "schedule_callback"
    SWITCH_LANGUAGE = "switch_language"
    MARK_DO_NOT_CALL = "mark_do_not_call"
    END_CALL = "end_call"
    RECORD_WHATSAPP_OPT_IN = "record_whatsapp_opt_in"


# Opting out and ending the call must always be possible.
REQUIRED_TOOLS = frozenset({ToolName.MARK_DO_NOT_CALL, ToolName.END_CALL})


# --- 4. Outcome schema -----------------------------------------------------------------------


class OutcomeLabel(_Model):
    key: Key
    label: ShortText
    description: LongText
    signals: tuple[ShortText, ...] = ()
    sub_labels: tuple[Key, ...] = ()


NO_SUB_LABEL = "none"


class OutcomeRef(_Model):
    """An outcome, optionally narrowed to one sub-label."""

    outcome: Key
    sub_label: Key | None = None


# Evidence an outcome can require: a successful tool call, or a field the analyser filled in.
Evidence = Annotated[str, Field(pattern=r"^(tool:[a-z_]+|field:[a-z][a-z0-9_]{0,39})$")]


class OutcomeRule(_Model):
    """The analyser's answer is rejected unless the call shows at least one piece of evidence.

    Example: a hot lead needs a booked visit or an application request.
    """

    when: OutcomeRef
    require_any: tuple[Evidence, ...] = Field(min_length=1)
    description: ShortText


class OutcomeSpec(_Model):
    labels: tuple[OutcomeLabel, ...] = Field(min_length=2)
    # JSON Schema of the "fields" object the analyser extracts from each call.
    fields_schema: dict[str, Any]
    next_actions: tuple[Key, ...] = Field(min_length=1)
    confidence_threshold: float = Field(0.75, ge=0.5, le=0.99)
    summary_max_chars: int = Field(400, ge=100, le=1000)
    rules: tuple[OutcomeRule, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> OutcomeSpec:
        keys = [label.key for label in self.labels]
        if len(set(keys)) != len(keys):
            raise ValueError("outcome label keys repeat")
        if any(NO_SUB_LABEL in label.sub_labels for label in self.labels):
            raise ValueError(f"sub-label {NO_SUB_LABEL!r} is reserved for labels without sub-labels")
        _check_strict_object_schema(self.fields_schema, "fields_schema")
        self._check_rules()
        return self

    def _check_rules(self) -> None:
        fields = set(self.fields_schema.get("properties", {}))
        seen: set[tuple[str, str | None]] = set()
        for rule in self.rules:
            ref = (rule.when.outcome, rule.when.sub_label)
            if ref in seen:
                raise ValueError(f"two outcome rules for {ref}")
            seen.add(ref)
            label = self.label(rule.when.outcome)
            if label is None:
                raise ValueError(f"outcome rule for unknown outcome {rule.when.outcome!r}")
            if rule.when.sub_label is not None and rule.when.sub_label not in label.sub_labels:
                raise ValueError(f"outcome {label.key!r} has no sub-label {rule.when.sub_label!r}")
            for evidence in rule.require_any:
                kind, _, name = evidence.partition(":")
                if kind == "field" and name not in fields:
                    raise ValueError(f"outcome rule needs unknown field {name!r}")

    def rules_for(self, outcome: str, sub_label: str) -> list[OutcomeRule]:
        return [
            rule
            for rule in self.rules
            if rule.when.outcome == outcome and rule.when.sub_label in (None, sub_label)
        ]

    def sub_label_values(self) -> set[str]:
        values = {NO_SUB_LABEL}
        for label in self.labels:
            values.update(label.sub_labels)
        return values

    def label(self, key: str) -> OutcomeLabel | None:
        return next((label for label in self.labels if label.key == key), None)


def _check_strict_object_schema(schema: dict[str, Any], where: str) -> None:
    """Strict structured output needs a closed object with every property required."""
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"{where} is not a valid JSON Schema: {exc.message}") from exc
    if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
        raise ValueError(f"{where} must be an object with additionalProperties false")
    properties = set(schema.get("properties", {}))
    if set(schema.get("required", [])) != properties:
        raise ValueError(f"{where} must list every property as required; use null for unknown values")


# --- 5. Follow-up playbook -------------------------------------------------------------------


class SystemTrigger(StrEnum):
    """Playbook triggers that do not come from the analyser's label."""

    UNREACHED = "unreached"  # no conversation after the last attempt
    DO_NOT_CALL = "do_not_call"
    VISIT_NO_SHOW = "visit_no_show"  # a booked visit was marked as missed


class PlaybookAction(StrEnum):
    SEND_WHATSAPP = "send_whatsapp"
    CREATE_TASK = "create_task"
    RETRY_CALL = "retry_call"
    RECALL = "recall"
    HUMAN_REVIEW = "human_review"
    MARK_INVALID = "mark_invalid"
    STOP_CALLING = "stop_calling"
    BLOCK_CONTACT = "block_contact"


class Anchor(StrEnum):
    OUTCOME = "outcome"  # when the outcome is recorded
    VISIT_SLOT = "visit_slot"  # the booked visit time; negative offsets run before it


class FieldCondition(_Model):
    """A test on one field the analyser extracted from the call; set exactly one of the tests.

    is_set: the field has a value (not null, empty or false), or with false, has none.
    equals: the field holds this value; for "no value" use is_set: false.
    includes: an array field holds this item, such as questions including fees.
    """

    field: Key
    is_set: bool | None = None
    equals: bool | int | str | None = None
    includes: Key | None = None

    @model_validator(mode="after")
    def _check(self) -> FieldCondition:
        given = [t for t in (self.is_set, self.equals, self.includes) if t is not None]
        if len(given) != 1:
            raise ValueError(f"a condition on {self.field!r} sets exactly one of is_set, equals, includes")
        return self


class PlaybookStep(_Model):
    action: PlaybookAction
    template: Key | None = None
    anchor: Anchor = Anchor.OUTCOME
    offset_minutes: int = Field(0, ge=-14 * 24 * 60, le=14 * 24 * 60)
    task_due_minutes: int | None = Field(None, ge=1, le=7 * 24 * 60)
    # Every condition must hold on the call's fields for the step to run; otherwise it is skipped.
    only_if: tuple[FieldCondition, ...] = Field((), max_length=5)
    # Skip the step when the person has written on WhatsApp, booked a visit or asked for a call
    # since it was planned: they are already talking to us, so the nudge or recall is not needed.
    skip_if_engaged: bool = False

    @model_validator(mode="after")
    def _check(self) -> PlaybookStep:
        if (self.action is PlaybookAction.SEND_WHATSAPP) != (self.template is not None):
            raise ValueError("a template is set on send_whatsapp steps and only there")
        if (self.action is PlaybookAction.CREATE_TASK) != (self.task_due_minutes is not None):
            raise ValueError("task_due_minutes is set on create_task steps and only there")
        if self.anchor is Anchor.OUTCOME and self.offset_minutes < 0:
            raise ValueError("a step cannot run before the outcome it reacts to")
        return self


PlaybookTrigger = OutcomeRef


class PlaybookRule(_Model):
    when: PlaybookTrigger
    steps: tuple[PlaybookStep, ...] = Field(min_length=1)


class TemplateCategory(StrEnum):
    UTILITY = "utility"  # confirmations and reminders: ₹0.115 a message
    MARKETING = "marketing"  # brochures and offers: ₹0.8631 a message


class WhatsAppTemplate(_Model):
    """A template the playbook needs. Approval status lives with the workspace, not the spec."""

    name: Key
    category: TemplateCategory
    language: Language
    purpose: ShortText


# --- 6. First touch and experiments ---------------------------------------------------------


class FirstTouchMode(StrEnum):
    # WhatsApp first; call the people who have not replied once the wait is over.
    CALL_IF_NO_REPLY = "call_if_no_reply"
    # WhatsApp only; call only the people who ask for a call (the template's "call me" button).
    # For old lists, whose enquiry is past the 7 days in which a call needs no other consent.
    CALL_ONLY_IF_ASKED = "call_only_if_asked"


class FirstTouch(_Model):
    """Open with a WhatsApp template before any call, to save call minutes.

    People with no WhatsApp opt-in are called as usual (call_if_no_reply), or left out
    (call_only_if_asked). A reply or a booking on WhatsApp means no call is needed; a tap on
    "call me" books one at the next calling time.
    """

    template: Key
    mode: FirstTouchMode = FirstTouchMode.CALL_IF_NO_REPLY
    wait_minutes: int = Field(120, ge=15, le=2 * 24 * 60)


class Variant(_Model):
    """One arm of an A/B test. What it leaves out is the campaign's own.

    An opening replaces the approved disclosure line for that language, so it goes through the same
    approval when the campaign is published: it must still say who is calling, that it is an AI
    assistant and that the call is recorded. `script_note` is added to the agent's script, such as
    an offer to mention.
    """

    key: Key
    label: ShortText
    weight: int = Field(50, ge=1, le=100)
    opening: dict[Language, LongText] = {}
    opening_without_contact_name: dict[Language, LongText] = {}
    script_note: LongText | None = None

    @model_validator(mode="after")
    def _check(self) -> Variant:
        Disclosure(opening=self.opening, opening_without_contact_name=self.opening_without_contact_name)
        return self

    @property
    def changes_something(self) -> bool:
        """False for the control arm: the campaign as approved."""
        return bool(self.opening or self.opening_without_contact_name or self.script_note)


class Experiment(_Model):
    """Split the campaign's contacts between two or three variants and compare their results.

    Each contact gets one variant for the whole campaign, chosen from their id, so a retry or a
    recall hears the same opening.
    """

    name: ShortText
    variants: tuple[Variant, ...] = Field(min_length=2, max_length=3)

    @model_validator(mode="after")
    def _check(self) -> Experiment:
        keys = [v.key for v in self.variants]
        if len(set(keys)) != len(keys):
            raise ValueError("experiment variant keys repeat")
        # One arm may be the campaign as approved (the control); at least one must differ.
        if not any(v.changes_something for v in self.variants):
            raise ValueError("no experiment variant changes anything")
        return self


# --- The whole campaign ----------------------------------------------------------------------


class CampaignSpec(_Model):
    campaign_type: CampaignType
    sector: Sector
    institution_name: Annotated[str, Field(max_length=200)] = ""

    contact_fields: tuple[ContactField, ...]
    audience: Audience = Audience()

    goal: Goal
    persona: Persona
    disclosure: Disclosure
    script: Script = Script()

    knowledge: Knowledge = Knowledge()
    tools: tuple[ToolName, ...]

    outcome: OutcomeSpec

    playbook: tuple[PlaybookRule, ...]
    whatsapp_templates: tuple[WhatsAppTemplate, ...] = ()

    calling: CallingRules = CallingRules()
    caller_id_ids: tuple[UUID, ...] = ()

    first_touch: FirstTouch | None = None
    experiment: Experiment | None = None

    @model_validator(mode="after")
    def _check(self) -> CampaignSpec:
        self._check_contact_fields()
        missing_openings = [
            lang.value for lang in self.persona.languages if lang not in self.disclosure.opening
        ]
        if missing_openings:
            raise ValueError(f"no disclosure opening for {', '.join(missing_openings)}")
        if len(set(self.tools)) != len(self.tools):
            raise ValueError("tools repeat")
        missing_tools = REQUIRED_TOOLS - set(self.tools)
        if missing_tools:
            raise ValueError(f"tools {sorted(t.value for t in missing_tools)} are required")
        for rule in self.outcome.rules:
            for evidence in rule.require_any:
                kind, _, name = evidence.partition(":")
                if kind == "tool" and name not in {t.value for t in self.tools}:
                    raise ValueError(f"outcome rule needs tool {name!r}, which the campaign does not offer")
        self._check_playbook()
        if len(set(self.caller_id_ids)) != len(self.caller_id_ids):
            raise ValueError("caller IDs repeat")
        if self.first_touch is not None and self.first_touch.template not in {
            t.name for t in self.whatsapp_templates
        }:
            raise ValueError(f"first touch uses undeclared WhatsApp template {self.first_touch.template!r}")
        self._check_experiment()
        return self

    def _check_experiment(self) -> None:
        if self.experiment is None:
            return
        languages = set(self.persona.languages)
        for variant in self.experiment.variants:
            extra = (set(variant.opening) | set(variant.opening_without_contact_name)) - languages
            if extra:
                raise ValueError(
                    f"variant {variant.key!r} has openings for languages the persona does not speak: "
                    f"{', '.join(sorted(lang.value for lang in extra))}"
                )

    def for_variant(self, key: str | None) -> CampaignSpec:
        """The spec as a contact given variant `key` hears it: openings and script note applied."""
        if self.experiment is None or key is None:
            return self
        variant = next((v for v in self.experiment.variants if v.key == key), None)
        if variant is None:
            return self
        disclosure = Disclosure(
            opening={**self.disclosure.opening, **variant.opening},
            opening_without_contact_name={
                **self.disclosure.opening_without_contact_name,
                **variant.opening_without_contact_name,
            },
        )
        script = self.script
        if variant.script_note:
            script = Script(questions=(*script.questions, variant.script_note), guardrails=script.guardrails)
        return self.model_copy(update={"disclosure": disclosure, "script": script})

    def _check_contact_fields(self) -> None:
        by_key = {f.key: f for f in self.contact_fields}
        if len(by_key) != len(self.contact_fields):
            raise ValueError("contact field keys repeat")
        for key in MANDATORY_FIELDS:
            if key not in by_key or not by_key[key].required:
                raise ValueError(f"contact field {key!r} must exist and be required")
        for key, field in by_key.items():
            if key in CORE_FIELDS and field.type is not CORE_FIELDS[key]:
                raise ValueError(f"contact field {key!r} must have type {CORE_FIELDS[key].value}")
            if key not in CORE_FIELDS and field.type is FieldType.PHONE:
                raise ValueError("only the phone field may have type phone")
        for ref in (self.audience.grade_field, self.audience.dob_field, self.audience.subject_name_field):
            if ref is not None and ref not in by_key:
                raise ValueError(f"audience refers to unknown contact field {ref!r}")
        if self.audience.dob_field and by_key[self.audience.dob_field].type is not FieldType.DATE:
            raise ValueError("the audience dob_field must have type date")
        self._check_openings_without_contact_name(by_key)

    def _check_openings_without_contact_name(self, by_key: dict[str, ContactField]) -> None:
        """A contact may arrive without a name, so every language needs a line that does not use one."""
        name = by_key.get("contact_name")
        if name is not None and name.required:
            return
        missing = [
            lang.value
            for lang in self.persona.languages
            if lang not in self.disclosure.opening_without_contact_name
        ]
        if missing:
            raise ValueError(
                "the contact name is optional, so each language needs an opening without it; "
                f"missing for {', '.join(missing)}"
            )
        # Without a contact name, {subject_name} has nothing to fall back on.
        subject = self.audience.subject_name_field
        if self.disclosure.uses_subject_name_without_contact() and (
            subject is None or not by_key[subject].required
        ):
            raise ValueError(
                "an opening without a contact name may use {subject_name} only when the audience's "
                "subject_name_field is a required field"
            )

    def _check_playbook(self) -> None:
        declared = {t.name for t in self.whatsapp_templates}
        if len(declared) != len(self.whatsapp_templates):
            raise ValueError("WhatsApp template names repeat")
        system = {t.value for t in SystemTrigger}
        seen: set[tuple[str, str | None]] = set()
        for rule in self.playbook:
            trigger = (rule.when.outcome, rule.when.sub_label)
            if trigger in seen:
                raise ValueError(f"two playbook rules for {trigger}")
            seen.add(trigger)
            label = self.outcome.label(rule.when.outcome)
            if label is None and rule.when.outcome not in system:
                raise ValueError(f"playbook rule for unknown outcome {rule.when.outcome!r}")
            if rule.when.sub_label is not None and (
                label is None or rule.when.sub_label not in label.sub_labels
            ):
                raise ValueError(f"outcome {rule.when.outcome!r} has no sub-label {rule.when.sub_label!r}")
            for step in rule.steps:
                if (
                    rule.when.outcome == SystemTrigger.VISIT_NO_SHOW.value
                    and step.anchor is Anchor.VISIT_SLOT
                ):
                    raise ValueError("a no-show step cannot be timed from the visit it missed")
                if step.template is not None and step.template not in declared:
                    raise ValueError(f"playbook uses undeclared WhatsApp template {step.template!r}")
                if step.only_if and label is None:
                    raise ValueError(f"playbook rule for {rule.when.outcome!r} has no call fields to test")
                for condition in step.only_if:
                    self._check_condition(condition)

    def _check_condition(self, condition: FieldCondition) -> None:
        schema = self.outcome.fields_schema.get("properties", {}).get(condition.field)
        if schema is None:
            raise ValueError(f"playbook condition on unknown field {condition.field!r}")
        if condition.includes is not None:
            types = schema.get("type")
            if "array" not in (types if isinstance(types, list) else [types]):
                raise ValueError(f"playbook condition: {condition.field!r} is not a list")
            allowed = schema.get("items", {}).get("enum")
            if allowed is not None and condition.includes not in allowed:
                field, item = condition.field, condition.includes
                raise ValueError(f"playbook condition: {field!r} never holds {item!r}")

    def field(self, key: str) -> ContactField | None:
        return next((f for f in self.contact_fields if f.key == key), None)
