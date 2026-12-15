"""The platform's ready-made WhatsApp templates and Flows: templates.yaml and flows/*.json.

Every workspace sends from the platform's one number, so one library serves them all; the
institution's name is a variable. Loading checks each template against WhatsApp's limits and
each Flow against what the conversation reads back, so a mistake fails a unit test instead of a
submission to Meta.

The library is also what the conversation knows about buttons: a template's quick reply can come
back with only its text, and `button_payloads` turns that text into the button's id.
"""

from __future__ import annotations

import json
import re
from functools import cached_property, lru_cache
from importlib import resources
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from reachloop.domain.campaigns.spec import TemplateCategory
from reachloop.domain.languages import Language
from reachloop.domain.replies import PLAIN_INTENTS, button_key

# What the journey worker can fill for a template (journeys._template_parameters).
VARIABLES = ("contact_name", "institution_name", "student_name", "visit_time")
BUTTON_PAYLOADS = frozenset({*(i.value for i in PLAIN_INTENTS), "call_me_back", "stop"})
FLOW_CATEGORIES = (
    "APPOINTMENT_BOOKING",
    "LEAD_GENERATION",
    "CONTACT_US",
    "CUSTOMER_SUPPORT",
    "SURVEY",
    "OTHER",
)
_VARIABLE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,99}$")]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LibraryButton(_Model):
    """A quick-reply button. WhatsApp shows three; more go behind "See all options"."""

    text: str = Field(min_length=1, max_length=25)
    payload: str

    @model_validator(mode="after")
    def _check(self) -> LibraryButton:
        if self.payload not in BUTTON_PAYLOADS:
            raise ValueError(f"button {self.text!r} carries unknown id {self.payload!r}")
        return self


class LibraryTemplate(_Model):
    name: Name
    category: TemplateCategory
    language: Language
    purpose: str = Field(min_length=1, max_length=200)
    header: str | None = Field(None, min_length=1, max_length=60)
    body: str = Field(min_length=1, max_length=1024)
    footer: str | None = Field(None, min_length=1, max_length=60)
    buttons: tuple[LibraryButton, ...] = Field((), max_length=10)

    @model_validator(mode="after")
    def _check(self) -> LibraryTemplate:
        names = _VARIABLE.findall(self.body)
        unknown = sorted({n for n in names if n not in VARIABLES})
        if unknown:
            raise ValueError(f"template {self.name!r} uses unknown variables {unknown}")
        stripped = self.body.strip()
        if stripped.startswith("{{") or stripped.endswith("}}"):
            raise ValueError(f"template {self.name!r}: a body may not start or end with a variable")
        for part, text in (("header", self.header), ("footer", self.footer)):
            if text is not None and ("{{" in text or "\n" in text):
                raise ValueError(f"template {self.name!r}: the {part} is one line with no variables")
        texts = [b.text for b in self.buttons]
        if len(set(texts)) != len(texts):
            raise ValueError(f"template {self.name!r} repeats a button")
        return self

    @property
    def variables(self) -> list[str]:
        """The body's named variables, in order of first use."""
        return list(dict.fromkeys(_VARIABLE.findall(self.body)))

    def render(self, values: dict[str, str]) -> str:
        """The body with its variables filled, as the recipient would read it."""
        return _VARIABLE.sub(lambda m: values.get(m.group(1), m.group(0)), self.body)

    def creation_payload(self, samples: dict[str, str]) -> dict[str, Any]:
        """The Graph API body that creates this template on a WhatsApp Business account."""
        from reachloop.channels.whatsapp_cloud import cloud_language

        components: list[dict[str, Any]] = []
        if self.header:
            components.append({"type": "HEADER", "format": "TEXT", "text": self.header})
        body: dict[str, Any] = {"type": "BODY", "text": self.body}
        if self.variables:
            body["example"] = {
                "body_text_named_params": [{"param_name": n, "example": samples[n]} for n in self.variables]
            }
        components.append(body)
        if self.footer:
            components.append({"type": "FOOTER", "text": self.footer})
        if self.buttons:
            buttons = [{"type": "QUICK_REPLY", "text": b.text} for b in self.buttons]
            components.append({"type": "BUTTONS", "buttons": buttons})
        return {
            "name": self.name,
            "language": cloud_language(self.language.value),
            "category": self.category.value.upper(),
            "parameter_format": "NAMED",
            "components": components,
        }


class LibraryFlow(_Model):
    name: Name
    file: str = Field(pattern=r"^[a-z_]+\.json$")
    category: Literal[FLOW_CATEGORIES]  # type: ignore[valid-type]
    screen: str = Field(pattern=r"^[A-Z][A-Z_]*$")
    purpose: str = Field(min_length=1, max_length=200)

    @cached_property
    def definition(self) -> dict[str, Any]:
        """The Flow JSON, as published to WhatsApp."""
        text = resources.files("reachloop.channels.library").joinpath("flows", self.file).read_text("utf-8")
        return json.loads(text)

    @cached_property
    def fields(self) -> dict[str, dict[str, str]]:
        """Each input of the Flow, with its fixed options' titles by id ({} for free text)."""
        found: dict[str, dict[str, str]] = {}
        for screen in self.definition.get("screens", []):
            for child in screen.get("layout", {}).get("children", []):
                if "name" in child:
                    source = child.get("data-source")
                    options = source if isinstance(source, list) else []
                    found[child["name"]] = {str(o["id"]): str(o["title"]) for o in options}
        return found

    def completion(self) -> dict[str, Any]:
        """The payload the Flow's last screen sends back."""
        for screen in self.definition.get("screens", []):
            for child in screen.get("layout", {}).get("children", []):
                action = child.get("on-click-action") or {}
                if action.get("name") == "complete":
                    return dict(action.get("payload") or {})
        return {}

    def label(self, field: str, value: str) -> str:
        """The title shown for a fixed option, else the value itself."""
        return self.fields.get(field, {}).get(value, value)

    def check(self) -> None:
        screens = {s.get("id"): s for s in self.definition.get("screens", [])}
        if self.screen not in screens:
            raise ValueError(f"flow {self.name!r} has no screen {self.screen!r}")
        payload = self.completion()
        if payload.get("flow") != self.name:
            raise ValueError(f"flow {self.name!r} must send flow={self.name!r} when it completes")
        for key, value in payload.items():
            if key != "flow" and value != f"${{form.{key}}}":
                raise ValueError(f"flow {self.name!r} sends {key!r} from somewhere other than its input")
            if key != "flow" and key not in self.fields:
                raise ValueError(f"flow {self.name!r} sends {key!r} but has no such input")


class Library(_Model):
    samples: dict[str, str]
    templates: tuple[LibraryTemplate, ...]
    flows: tuple[LibraryFlow, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Library:
        missing = [v for v in VARIABLES if not self.samples.get(v)]
        if missing:
            raise ValueError(f"samples are missing for {missing}")
        keys = [(t.name, t.language) for t in self.templates]
        if len(set(keys)) != len(keys):
            raise ValueError("a template name and language repeat")
        if len({f.name for f in self.flows}) != len(self.flows):
            raise ValueError("a flow name repeats")
        meaning: dict[str, str] = {}
        for template in self.templates:
            for button in template.buttons:
                key = button_key(button.text)
                if meaning.setdefault(key, button.payload) != button.payload:
                    raise ValueError(f"button {button.text!r} means two different things")
        for flow in self.flows:
            flow.check()
        return self

    def template(self, name: str, language: str | None = None) -> LibraryTemplate | None:
        for template in self.templates:
            if template.name == name and (language is None or template.language.value == language):
                return template
        return None

    def flow(self, name: str) -> LibraryFlow | None:
        return next((f for f in self.flows if f.name == name), None)

    @cached_property
    def button_payloads(self) -> dict[str, str]:
        """Each quick-reply text, matched loosely, and the id it stands for."""
        return {button_key(b.text): b.payload for t in self.templates for b in t.buttons}


@lru_cache(maxsize=1)
def message_library() -> Library:
    text = resources.files("reachloop.channels.library").joinpath("templates.yaml").read_text("utf-8")
    return Library.model_validate(yaml.safe_load(text))
