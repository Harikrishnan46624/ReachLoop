"""The post-call check of what the agent said against its sources."""

from decimal import Decimal

from reachloop.domain.grounding import allowed_figures, figure_label, unsourced_statements


def test_only_sentences_with_unsourced_figures_are_returned():
    allowed = allowed_figures(["Grade 6 tuition is Rs 85,000 a year. Visits run 10:30 to 12:00."])
    found = unsourced_statements(
        [
            "Grade 6 tuition is 85 thousand rupees. The bus costs 12,500 a year.",
            "Visits start at 10:30. Hostel is two lakh.",
        ],
        allowed,
    )
    assert [s.sentence for s in found] == ["The bus costs 12,500 a year.", "Hostel is two lakh."]
    assert found[0].figures == {Decimal(12500)} and found[1].figures == {Decimal(200000)}


def test_conversational_small_numbers_pass():
    assert unsourced_statements(["Give me one moment, just two minutes."], allowed_figures([])) == []


def test_figure_labels_mask_phone_length_numbers():
    assert figure_label(Decimal(12500)) == "12,500"
    assert figure_label(Decimal("2.5")) == "2.5"
    assert figure_label(Decimal(9810000001)) == "a long number"
    assert figure_label(Decimal(10_000_000)) == "10,000,000"  # a crore is still shown
