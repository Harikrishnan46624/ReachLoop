import uuid

import pytest
from pydantic import ValidationError

from reachloop.domain.campaigns.outcome_schema import outcome_json_schema, validate_outcome
from reachloop.domain.campaigns.publish_checks import CallerIdInfo, PublishContext, run_publish_checks
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.campaigns.templates import (
    TemplateNotFound,
    TemplateRegistry,
    parse_template,
    template_registry,
)
from tests.factories import admissions_spec

# The sample output from the product document's worked example.
SAMPLE_OUTCOME = {
    "outcome": "lead",
    "sub_label": "hot",
    "confidence": 0.93,
    "language": "en-ml",
    "fields": {
        "grade": "6",
        "visit_slot": "2026-12-12T10:30+05:30",
        "visitors": 2,
        "questions": ["fees", "transport"],
        "objection": None,
        "application_requested": False,
        "counsellor_requested": False,
        "objection_category": None,
        "competitor": None,
    },
    "summary": "Father keen. Campus visit booked Saturday 10:30 with mother. Asked about fees and the Kakkanad bus.",
    "next_action": "send_visit_confirmation",
}


def spec_dict() -> dict:
    return admissions_spec().model_dump(mode="json")


# --- Templates -------------------------------------------------------------------------------


def test_admissions_template_is_registered():
    template = template_registry().get("admissions")
    assert template.meta.version == "1.8.0"
    assert template_registry().get("admissions", "1.8.0") is template
    assert "objection_category" in template.spec.outcome.fields_schema["properties"]
    assert "counsellor_callback" in template.spec.outcome.next_actions
    questions = template.spec.outcome.fields_schema["properties"]["questions"]
    assert questions["uniqueItems"] and questions["maxItems"] == len(questions["items"]["enum"])
    # Short enough to be heard before people start saying "Hello?" over it.
    assert len(template.spec.disclosure.opening["en-IN"].split()) <= 22
    assert (
        "virtual assistant" in template_registry().get("admissions", "1.3.0").spec.disclosure.opening["en-IN"]
    )
    assert template_registry().get("admissions", "1.2.0").spec.field("contact_name").required
    assert template_registry().get("admissions", "1.1.0").spec.outcome.rules
    # Older versions stay loadable: published campaigns keep pointing at them.
    assert template_registry().get("admissions", "1.0.0").spec.outcome.rules == ()
    with pytest.raises(TemplateNotFound):
        template_registry().get("admissions", "9.9.9")
    with pytest.raises(TemplateNotFound):
        template_registry().get("bakery")


def test_latest_templates_are_listed_by_key_whatever_the_load_order():
    # Directory order differs between filesystems (alphabetical on NTFS, hash order on ext4),
    # so the listing must not depend on the order the files were read in.
    shipped = template_registry()
    loaded_backwards = TemplateRegistry(
        [shipped.get("reactivation"), shipped.get("admissions", "1.0.0"), shipped.get("admissions")]
    )
    assert [(t.meta.key, t.meta.version) for t in loaded_backwards.latest()] == [
        ("admissions", "1.8.0"),
        ("reactivation", shipped.get("reactivation").meta.version),
    ]
    assert [t.meta.key for t in shipped.latest()] == sorted(t.meta.key for t in shipped.latest())


def test_spec_survives_a_json_round_trip():
    spec = admissions_spec()
    assert CampaignSpec.model_validate(spec.model_dump(mode="json")) == spec


def test_template_files_must_have_exactly_two_sections():
    with pytest.raises(ValueError):
        parse_template("template: {}\n")


# --- Structural validation -------------------------------------------------------------------


def _without(items: list, key: str, value) -> list:
    return [i for i in items if i[key] != value]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["contact_fields"].__setitem__(slice(None), _without(d["contact_fields"], "key", "phone")),
        lambda d: d["tools"].remove("mark_do_not_call"),
        lambda d: d["disclosure"]["opening"].pop("ml-IN"),
        lambda d: d["disclosure"]["opening"].__setitem__("en-IN", "Hi {unknown_placeholder}"),
        lambda d: d["persona"]["voices"].pop("hi-IN"),
        lambda d: d["persona"].__setitem__("default_language", "ta-IN"),
        lambda d: d["playbook"][0]["when"].__setitem__("outcome", "maybe"),
        lambda d: d["playbook"][0]["when"].__setitem__("sub_label", "lukewarm"),
        lambda d: d["playbook"][0]["steps"][0].__setitem__("template", "not_declared"),
        lambda d: d["playbook"].append(d["playbook"][0]),
        lambda d: d["outcome"]["fields_schema"].__setitem__("additionalProperties", True),
        lambda d: d["outcome"]["fields_schema"]["required"].remove("objection"),
        lambda d: d["outcome"]["labels"][1].__setitem__("sub_labels", ["none"]),
        lambda d: d["calling"].__setitem__("window_end", "22:00:00"),
        lambda d: d.__setitem__("surprise", True),
        lambda d: d["audience"].__setitem__("dob_field", "grade"),
        # The contact name is optional, so every language needs a line that does not use it...
        lambda d: d["disclosure"]["opening_without_contact_name"].pop("hi-IN"),
        lambda d: d["disclosure"]["opening_without_contact_name"].__setitem__("en-IN", "Hi {contact_name}"),
        # ...and that line may name the student only when every row has a student name.
        lambda d: _field(d, "student_name").__setitem__("required", False),
        lambda d: _field(d, "phone").__setitem__("required", False),
    ],
)
def test_structural_mistakes_are_rejected(mutate):
    data = spec_dict()
    mutate(data)
    with pytest.raises(ValidationError):
        CampaignSpec.model_validate(data)


def _field(data: dict, key: str) -> dict:
    return next(f for f in data["contact_fields"] if f["key"] == key)


def test_only_the_number_and_student_name_are_required():
    spec = admissions_spec()
    assert [f.key for f in spec.contact_fields if f.required] == ["student_name", "phone"]


def test_a_required_contact_name_needs_no_opening_without_it():
    data = spec_dict()
    _field(data, "contact_name")["required"] = True
    data["disclosure"]["opening_without_contact_name"] = {}
    _field(data, "student_name")["required"] = False
    assert CampaignSpec.model_validate(data).disclosure.opening_without_contact_name == {}


# --- Outcome schema --------------------------------------------------------------------------


def test_outcome_schema_matches_the_technical_design():
    schema = outcome_json_schema(admissions_spec().outcome)
    assert schema["properties"]["outcome"]["enum"] == ["lead", "unclear", "not_interested", "not_a_lead"]
    assert schema["properties"]["sub_label"]["enum"] == ["hot", "warm", "none"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])


def test_product_doc_sample_outcome_is_valid():
    assert validate_outcome(SAMPLE_OUTCOME, admissions_spec().outcome) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"outcome": "maybe"}, "outcome"),
        ({"confidence": 1.5}, "confidence"),
        ({"sub_label": "none"}, "sub_label"),  # a lead needs hot or warm
        ({"outcome": "not_interested"}, "sub_label"),  # takes no sub-label
        ({"fields": {**SAMPLE_OUTCOME["fields"], "budget": 5}}, "fields"),
        ({"summary": "x" * 401}, "summary"),
        ({"next_action": "send_flowers"}, "next_action"),
    ],
)
def test_invalid_outcomes_are_explained(change, expected):
    errors = validate_outcome({**SAMPLE_OUTCOME, **change}, admissions_spec().outcome)
    assert errors and errors[0].startswith(expected)


def test_missing_keys_are_reported():
    errors = validate_outcome(
        {k: v for k, v in SAMPLE_OUTCOME.items() if k != "summary"}, admissions_spec().outcome
    )
    assert any("summary" in e for e in errors)


# --- Publish checks --------------------------------------------------------------------------

CALLER = uuid.uuid4()
KNOWLEDGE = uuid.uuid4()
ALL_TEMPLATES = frozenset((t.name, t.language.value) for t in admissions_spec().whatsapp_templates)


def ready_spec(**changes):
    values = {
        "institution_name": "Greenfield Academy",
        "caller_id_ids": [str(CALLER)],
        "knowledge": {"knowledge_set_id": str(KNOWLEDGE)},
        **changes,
    }
    return admissions_spec(**values)


def ready_context(**changes) -> PublishContext:
    values = dict(
        workspace_a2p_declared=True,
        workspace_regulated=False,
        caller_ids={CALLER: CallerIdInfo(series="140", declared=True, active=True)},
        knowledge_approved=True,
        approved_whatsapp_templates=ALL_TEMPLATES,
    )
    values.update(changes)
    return PublishContext(**values)


def test_a_complete_campaign_passes():
    assert run_publish_checks(ready_spec(), ready_context()) == []


def test_the_bare_template_fails_closed():
    codes = {
        f.code
        for f in run_publish_checks(admissions_spec(), ready_context(approved_whatsapp_templates=frozenset()))
    }
    assert codes == {
        "institution_name_missing",
        "caller_id_missing",
        "knowledge_missing",
        "whatsapp_template_not_approved",
    }


@pytest.mark.parametrize(
    ("context_changes", "code"),
    [
        ({"workspace_a2p_declared": False}, "a2p_not_declared"),
        ({"caller_ids": {}}, "caller_id_unknown"),
        ({"caller_ids": {CALLER: CallerIdInfo("1600", True, True)}}, "caller_id_series_mismatch"),
        ({"caller_ids": {CALLER: CallerIdInfo("140", False, True)}}, "caller_id_not_declared"),
        ({"caller_ids": {CALLER: CallerIdInfo("140", True, False)}}, "caller_id_inactive"),
        ({"knowledge_approved": False}, "knowledge_not_approved"),
        (
            {"approved_whatsapp_templates": ALL_TEMPLATES - {("thank_you", "en-IN")}},
            "whatsapp_template_not_approved",
        ),
    ],
)
def test_each_readiness_gap_blocks_publishing(context_changes, code):
    assert code in {f.code for f in run_publish_checks(ready_spec(), ready_context(**context_changes))}


def test_service_campaigns_need_a_regulated_workspace_and_1600_numbers():
    spec = ready_spec(campaign_type="service")
    codes = {f.code for f in run_publish_checks(spec, ready_context())}
    assert codes == {"service_needs_regulated_entity", "caller_id_series_mismatch"}
    ok = ready_context(workspace_regulated=True, caller_ids={CALLER: CallerIdInfo("1600", True, True)})
    assert run_publish_checks(spec, ok) == []


# --- The platform's number, for campaigns without a caller ID of their own -------------------

PLATFORM = CallerIdInfo(series="140", declared=True, active=True)


def test_a_campaign_without_a_caller_id_publishes_on_the_platforms_number():
    spec = ready_spec(caller_id_ids=[])
    assert run_publish_checks(spec, ready_context(caller_ids={}, platform_caller=PLATFORM)) == []
    # Without a platform number it has no number at all.
    codes = {f.code for f in run_publish_checks(spec, ready_context(caller_ids={}))}
    assert codes == {"caller_id_missing"}


@pytest.mark.parametrize(
    ("platform", "code"),
    [
        (CallerIdInfo("140", False, True), "caller_id_not_declared"),
        (CallerIdInfo("1600", True, True), "caller_id_series_mismatch"),
        (CallerIdInfo(None, True, True), "caller_id_series_mismatch"),  # e.g. a US number
    ],
)
def test_the_platforms_number_passes_the_same_checks_as_a_workspaces(platform, code):
    spec = ready_spec(caller_id_ids=[])
    failures = run_publish_checks(spec, ready_context(caller_ids={}, platform_caller=platform))
    assert [f.code for f in failures] == [code]
    assert "platform" in failures[0].message


def test_a_platform_number_allowed_any_series_skips_only_the_series_check():
    spec = ready_spec(caller_id_ids=[])
    landline = CallerIdInfo(None, True, True, any_series=True)
    assert run_publish_checks(spec, ready_context(caller_ids={}, platform_caller=landline)) == []
    undeclared = CallerIdInfo(None, False, True, any_series=True)
    failures = run_publish_checks(spec, ready_context(caller_ids={}, platform_caller=undeclared))
    assert [f.code for f in failures] == ["caller_id_not_declared"]


def test_a_campaign_with_its_own_caller_id_ignores_the_platforms_number():
    broken = CallerIdInfo(None, False, True)
    assert run_publish_checks(ready_spec(), ready_context(platform_caller=broken)) == []
    own_undeclared = ready_context(
        caller_ids={CALLER: CallerIdInfo("140", False, True)}, platform_caller=PLATFORM
    )
    codes = {f.code for f in run_publish_checks(ready_spec(), own_undeclared)}
    assert codes == {"caller_id_not_declared"}  # no silent switch to the platform's number
