"""A rewritten prompt keeps its predecessor's contract: the same variables, the same split between
the cached system part and the per-turn user part, and every rule the platform depends on."""

from __future__ import annotations

import pytest

from reachloop.prompts import prompt_registry

REWRITES = [
    ("voice_agent", "1.3.0", "1.4.0"),
    ("voice_agent", "1.4.0", "1.5.0"),
    ("voice_agent", "1.5.0", "1.6.0"),
    ("voice_agent_inbound", "1.2.0", "1.3.0"),
    ("whatsapp_assistant", "1.2.0", "1.3.0"),
    ("whatsapp_assistant", "1.2.0", "1.4.0"),
    ("whatsapp_assistant", "1.4.0", "1.5.0"),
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
# Rewrites that add variables: the predecessor's variables stay, in the same part of the prompt.
EXTENSIONS = [("call_analyser", "1.1.0", "1.2.0", {"field_guide"})]
_EXTENSION_REQUIRED = {
    "call_analyser": [
        "{field_guide}",
        "never label that unclear",
        "counsellor_callback",
        "the agent offered or mentioned it",
        "only topics the caller raised",
        "no visit\n    was agreed",
    ],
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


@pytest.mark.parametrize(("prompt_id", "old_version", "new_version", "added"), EXTENSIONS)
def test_an_extension_keeps_its_predecessors_contract(prompt_id, old_version, new_version, added):
    old = prompt_registry().get(prompt_id, old_version)
    new = prompt_registry().get(prompt_id, new_version)
    assert set(new.variables) == set(old.variables) | added
    values = {name: f"<{name}>" for name in new.variables}
    old_values = {name: values[name] for name in old.variables}
    old_system, new_system = old.render(**old_values)[0].content, new.render(**values)[0].content
    for name in old.variables:
        assert (f"<{name}>" in new_system) == (f"<{name}>" in old_system), name
    text = " ".join((new.system + new.user).split())
    for phrase in [*REQUIRED[prompt_id], *_EXTENSION_REQUIRED[prompt_id]]:
        assert " ".join(phrase.split()) in text, f"{new.ref} lost {phrase!r}"


# Rules a version added on top of its predecessor's, from what went wrong on live calls.
ADDED_RULES = {
    ("voice_agent", "1.6.0"): [
        "You are {persona_name}, phoning parents on behalf of",
        "You opened the call by saying you are an AI assistant",
        "answer plainly and calmly",
        "Never claim or suggest you are a person",
        "ask how many people will come, then book it with that number",
        "Copy the slot_id exactly as list_visit_slots returned it",
    ],
    ("voice_agent", "1.5.0"): [
        "ask your question again",
        'never join two questions with "and" or "or"',
        "ask again in other words",
        "once a visit is booked, do not ask when they will decide",
        "never say it worked",
        "Do not call schedule_callback for this",
        "Never ask whether they need anything else, in any language",
        "call end_call in that same reply",
    ],
    ("whatsapp_assistant", "1.5.0"): [
        "never call it a counsellor's call",
        "Only what the person said and what the system did",
        "Dates and times exactly as given",
        "A promise is an open item until",
    ],
}


@pytest.mark.parametrize(("prompt_id", "version"), list(ADDED_RULES))
def test_a_version_keeps_the_rules_it_added(prompt_id: str, version: str):
    prompt = prompt_registry().get(prompt_id, version)
    text = " ".join((prompt.system + prompt.user).split())
    for phrase in ADDED_RULES[(prompt_id, version)]:
        assert phrase in text, f"{prompt.ref} lost {phrase!r}"
