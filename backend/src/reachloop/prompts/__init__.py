"""Versioned prompt files, kept apart from the code that uses them.

Each prompt is a YAML file at prompts/<id>/<semver>.yaml. A campaign's outcome records the
exact prompt id, version and content hash it was produced with, and a prompt change ships
only after the regression evaluation passes.
"""

from __future__ import annotations

import hashlib
import string
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from reachloop.llm.types import ChatMessage


class _PromptFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    description: str
    variables: tuple[str, ...]
    system: str
    # Empty for prompts that only set up a conversation, such as the voice agent's.
    user: str = ""
    # Sent after an invalid answer, with {errors}; optional.
    repair: str | None = None


def _fields(template: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


@dataclass(frozen=True)
class Prompt:
    id: str
    version: str
    sha256: str
    variables: tuple[str, ...]
    system: str
    user: str
    repair: str | None

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    def render(self, **values: Any) -> list[ChatMessage]:
        missing = set(self.variables) - set(values)
        extra = set(values) - set(self.variables)
        if missing or extra:
            raise ValueError(f"{self.ref}: missing {sorted(missing)}, unexpected {sorted(extra)}")
        strings = {k: str(v) for k, v in values.items()}
        messages = [ChatMessage("system", self.system.format_map(strings))]
        if self.user:
            messages.append(ChatMessage("user", self.user.format_map(strings)))
        return messages

    def render_system(self, **values: Any) -> str:
        return self.render(**values)[0].content

    def render_repair(self, errors: list[str]) -> ChatMessage:
        if self.repair is None:
            raise ValueError(f"{self.ref} has no repair message")
        return ChatMessage("user", self.repair.format_map({"errors": "\n".join(f"- {e}" for e in errors)}))


def parse_prompt(text: str) -> Prompt:
    data = _PromptFile.model_validate(yaml.safe_load(text))
    used = _fields(data.system) | _fields(data.user)
    if used != set(data.variables):
        raise ValueError(
            f"{data.id}@{data.version}: variables {sorted(data.variables)} do not match the "
            f"placeholders used {sorted(used)}"
        )
    if data.repair is not None and _fields(data.repair) != {"errors"}:
        raise ValueError(f"{data.id}@{data.version}: the repair message takes only {{errors}}")
    return Prompt(
        id=data.id,
        version=data.version,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        variables=data.variables,
        system=data.system,
        user=data.user,
        repair=data.repair,
    )


class PromptRegistry:
    def __init__(self, prompts: list[Prompt]) -> None:
        self._prompts: dict[tuple[str, str], Prompt] = {}
        for prompt in prompts:
            if (prompt.id, prompt.version) in self._prompts:
                raise ValueError(f"prompt {prompt.ref} defined twice")
            self._prompts[(prompt.id, prompt.version)] = prompt

    def get(self, prompt_id: str, version: str) -> Prompt:
        try:
            return self._prompts[(prompt_id, version)]
        except KeyError:
            raise LookupError(f"no prompt {prompt_id}@{version}") from None


@lru_cache
def prompt_registry() -> PromptRegistry:
    root = resources.files("reachloop.prompts")
    prompts = []
    for folder in root.iterdir():
        if folder.is_dir() and not folder.name.startswith("_"):
            for entry in folder.iterdir():
                if entry.name.endswith(".yaml"):
                    prompt = parse_prompt(entry.read_text(encoding="utf-8"))
                    if prompt.id != folder.name or f"{prompt.version}.yaml" != entry.name:
                        raise ValueError(
                            f"prompt file {folder.name}/{entry.name} does not match its contents"
                        )
                    prompts.append(prompt)
    return PromptRegistry(prompts)
