"""Industry templates: a ready-made CampaignSpec per industry, shipped as YAML in the package.

A new industry is a new YAML file, not new code.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from importlib.resources.abc import Traversable

import yaml
from pydantic import BaseModel, ConfigDict, Field

from reachloop.domain.campaigns.spec import CampaignSpec


class TemplateMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    title: str
    description: str


@dataclass(frozen=True)
class Template:
    meta: TemplateMeta
    spec: CampaignSpec

    @property
    def version_tuple(self) -> tuple[int, ...]:
        return tuple(int(part) for part in self.meta.version.split("."))


class TemplateNotFound(LookupError):
    pass


class TemplateRegistry:
    def __init__(self, templates: list[Template]) -> None:
        self._by_key: dict[str, list[Template]] = {}
        for template in templates:
            versions = self._by_key.setdefault(template.meta.key, [])
            if any(t.meta.version == template.meta.version for t in versions):
                raise ValueError(f"template {template.meta.key} {template.meta.version} defined twice")
            versions.append(template)
        for versions in self._by_key.values():
            versions.sort(key=lambda t: t.version_tuple)

    def get(self, key: str, version: str | None = None) -> Template:
        versions = self._by_key.get(key)
        if not versions:
            raise TemplateNotFound(f"no template {key!r}")
        if version is None:
            return versions[-1]
        for template in versions:
            if template.meta.version == version:
                return template
        raise TemplateNotFound(f"no template {key!r} at version {version}")

    def latest(self) -> list[Template]:
        """The newest version of every template, ordered by key so listings are stable."""
        return [self._by_key[key][-1] for key in sorted(self._by_key)]


def parse_template(text: str) -> Template:
    document = yaml.safe_load(text)
    if not isinstance(document, dict) or set(document) != {"template", "spec"}:
        raise ValueError("a template file holds exactly two keys: template and spec")
    return Template(
        meta=TemplateMeta.model_validate(document["template"]),
        spec=CampaignSpec.model_validate(document["spec"]),
    )


def _yaml_files(root: Traversable) -> list[Traversable]:
    found: list[Traversable] = []
    # iterdir() order depends on the filesystem (alphabetical on NTFS, hash order on ext4).
    for entry in sorted(root.iterdir(), key=lambda e: e.name):
        if entry.is_dir():
            found.extend(_yaml_files(entry))
        elif entry.name.endswith(".yaml"):
            found.append(entry)
    return found


@lru_cache
def template_registry() -> TemplateRegistry:
    root = resources.files("reachloop.templates")
    return TemplateRegistry([parse_template(f.read_text(encoding="utf-8")) for f in _yaml_files(root)])
