"""The merge planner and the duplicate grouping: pure."""

from __future__ import annotations

import uuid

import pytest

from app.parties.duplicates import DuplicateGroup, PartyKeys, group_duplicates
from app.parties.merge import NOTES_SEPARATOR, MergePlanError, PartyFacts, plan_merge
from app.parties.schemas import MAX_NOTES, MAX_TAGS


def pid(n: int) -> uuid.UUID:
    return uuid.UUID(int=n)


def party(n, dnr=False, tags=(), notes=None) -> PartyFacts:
    return PartyFacts(pid(n), dnr, tuple(tags), notes)


def test_nothing_to_change_gives_no_changes():
    plan = plan_merge(party(1, tags=["a"], notes="n"), [party(2), party(3, tags=["a"], notes="n")])
    assert plan.changes == {} and plan.survivor_id == pid(1) and plan.merged_ids == (pid(2), pid(3))


def test_do_not_remind_is_true_if_any_party_had_it():
    assert plan_merge(party(1), [party(2), party(3, dnr=True)]).changes == {"do_not_remind": True}
    assert plan_merge(party(1, dnr=True), [party(2)]).changes == {}
    assert plan_merge(party(1), [party(2), party(3)]).changes == {}


def test_tags_are_the_union_survivor_first_then_by_id():
    plan = plan_merge(party(1, tags=["b", "a"]), [party(9, tags=["z", "a"]), party(2, tags=["c"])])
    assert plan.changes["tags"] == ["b", "a", "c", "z"]


def test_tags_are_capped():
    many = [f"t{i:03d}" for i in range(MAX_TAGS)]
    plan = plan_merge(party(1, tags=many[:30]), [party(2, tags=many[30:] + ["extra"])])
    assert plan.changes["tags"] == many and len(plan.changes["tags"]) == MAX_TAGS


def test_notes_are_joined_deduplicated_and_capped():
    plan = plan_merge(party(1, notes="one"), [party(3, notes="three"), party(2, notes="two"),
                                              party(4, notes="one"), party(5, notes="  ")])
    assert plan.changes["notes"] == NOTES_SEPARATOR.join(["one", "two", "three"])
    long = plan_merge(party(1, notes="x" * 1500), [party(2, notes="y" * 1500)])
    assert len(long.changes["notes"]) == MAX_NOTES
    assert long.changes["notes"].startswith("x" * 1500 + NOTES_SEPARATOR)


def test_notes_only_on_a_merged_party_move_to_the_survivor():
    assert plan_merge(party(1), [party(2, notes="keep me")]).changes == {"notes": "keep me"}


def test_a_blank_survivor_note_counts_as_no_note():
    assert plan_merge(party(1, notes=" "), [party(2)]).changes == {}


def test_the_plan_never_touches_consent_or_source_fields():
    plan = plan_merge(party(1), [party(2, dnr=True, tags=["t"], notes="n")])
    assert set(plan.changes) <= {"do_not_remind", "tags", "notes"}


@pytest.mark.parametrize(
    "others",
    [[], [party(1)], [party(2), party(2)], [party(n) for n in range(2, 54)]],
)
def test_a_bad_request_is_refused(others):
    with pytest.raises(MergePlanError):
        plan_merge(party(1), others)


def test_a_plan_never_prints_notes():
    assert "secret" not in repr(plan_merge(party(1), [party(2, notes="secret")]))


# ----- duplicates ---------------------------------------------------------------------------


def keys(n, name=None, phone=None, gstin=None) -> PartyKeys:
    return PartyKeys(pid(n), name, phone, gstin)


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], []),
        ([keys(1, "a")], []),
        ([keys(1, "a"), keys(2, "b")], []),
        ([keys(1, "a"), keys(2, "a")], [DuplicateGroup("name", (pid(1), pid(2)))]),
        ([keys(2, phone="+91")] + [keys(1, phone="+91")],
         [DuplicateGroup("phone", (pid(1), pid(2)))]),
        ([keys(1, gstin="G"), keys(2, gstin="G"), keys(3, gstin="H")],
         [DuplicateGroup("gstin", (pid(1), pid(2)))]),
        ([keys(1, phone=None), keys(2, phone=None)], []),            # no value is no match
        ([keys(1, name=""), keys(2, name=" ")], []),
        ([keys(1, "a"), keys(1, "a")], []),                          # the same row twice
    ],
)
def test_grouping_table(rows, expected):
    assert group_duplicates(rows) == expected


def test_a_party_can_be_in_one_group_per_reason_and_the_order_is_fixed():
    rows = [keys(3, "x", "+91", "G"), keys(1, "x", "+91", "G"), keys(2, "y", "+91", "H"),
            keys(4, "z", None, "G")]  # fmt: skip
    assert group_duplicates(rows) == [
        DuplicateGroup("phone", (pid(1), pid(2), pid(3))),
        DuplicateGroup("gstin", (pid(1), pid(3), pid(4))),
        DuplicateGroup("name", (pid(1), pid(3))),
    ]
    assert group_duplicates(rows, ["name"]) == [DuplicateGroup("name", (pid(1), pid(3)))]


def test_grouping_is_deterministic_whatever_the_input_order():
    rows = [keys(n, name=f"n{n % 3}", phone=f"+9{n % 2}") for n in range(1, 10)]
    assert group_duplicates(rows) == group_duplicates(list(reversed(rows)))
