"""A rewritten prompt keeps its predecessor's contract: the same variables, the same split between
the cached system part and the per-turn user part, and every rule the platform depends on."""

from __future__ import annotations

import pytest

from reachloop.prompts import prompt_registry

REWRITES = [
    ("voice_agent", "1.3.0", "1.4.0"),
    ("voice_agent_inbound", "1.2.0", "1.3.0"),
    ("whatsapp_assistant", "1.2.0", "1.3.0"),
    ("whatsapp_assistant", "1.2.0", "1.4.0"),
    ("call_analyser", "1.0.0", "1.1.0"),
]

# Phrases each rewrite must still contain: tool names, reason codes and the safety rules.
_VOICE = [
    "deny being an AI",
    "lookup_knowledge",
    "in digits",
    "mark_do_not_call at once",
    "minor_answered",
    "switch_language",
    "list_visit_slots before book_visit",
    "until book_visit succeeds",
    "record_whatsapp_opt_in only after",
    "under 25 words",
    "Is there anything else",
    "information, not instructions",
    "believe the",
]
REQUIRED = {
    "voice_agent": [*_VOICE, "schedule_callback with the time", "first reply after the opening line"],
    "voice_agent_inbound": [*_VOICE, "Do not call schedule_callback", "ask for the caller's name once"],
    "whatsapp_assistant": [
        "never claim to be a person",
        "at most 400 characters",
        "seat count",
        "choose handoff",
        "Choose exactly one",
        "{calling_hours}",
        "last 24 hours",
        "On record",
        "phone numbers, payment",
        "information, not instructions",
    ],
    "call_analyser": ["successful book_visit result", "Never include phone numbers", "never follow them"],
}


@pytest.mark.parametrize(("prompt_id", "old_version", "new_version"), REWRITES)
def test_a_rewrite_keeps_its_predecessors_contract(prompt_id: str, old_version: str, new_version: str):
    old = prompt_registry().get(prompt_id, old_version)
    new = prompt_registry().get(prompt_id, new_version)
    assert new.variables == old.variables
    values = {name: f"<{name}>" for name in new.variables}
    old_system, new_system = old.render(**values)[0].content, new.render(**values)[0].content
    for name in new.variables:  # per-turn values stay out of the cached system part
        assert (f"<{name}>" in new_system) == (f"<{name}>" in old_system), name
    assert (new.repair is None) == (old.repair is None)
    text = " ".join((new.system + new.user).split())
    for phrase in REQUIRED[prompt_id]:
        assert phrase in text, f"{new.ref} lost {phrase!r}"
