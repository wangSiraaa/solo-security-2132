"""Tests for the training-room card handover task card."""

from __future__ import annotations

import json

import pytest

from privacy_desk.training import (
    AuthorityError,
    ImmutableRecordError,
    SERVICE_SEALED,
    SERVICE_SHARED,
    TraySafetyError,
)
from privacy_desk.training_brief import (
    C1,
    C2,
    MISSING_CARD,
    run_training_brief,
)

BRIEF = run_training_brief()
MAIN = BRIEF.data["main"]


def test_brief_answers_that_old_acceptance_does_not_guarantee_next_class():
    assert BRIEF.selected_service == SERVICE_SHARED
    assert MAIN["decision"]["can_start"] is True
    assert "不能仅凭" in BRIEF.answer
    assert MAIN["decision"]["selected_service"] == SERVICE_SHARED


def test_main_shared_counter_completes_real_issue_answer_and_return():
    totals = MAIN["selected_inventory"]["totals"]
    assert totals["previous_manifest_cards"] == 12
    assert totals["previous_confirmed_returned"] == 12
    assert totals["next_manifest_cards"] == 16
    assert totals["actually_issued_seat_batches"] == 8
    assert totals["actually_issued_cards"] == 16
    assert totals["anonymous_answer_slips"] == 8

    assert MAIN["decision"]["actual_issue_at"] == "10:00"
    assert MAIN["decision"]["actual_answer_submitted_at"] == "10:28"
    assert MAIN["decision"]["actual_cards_returned_at"] == "10:34"

    for table in MAIN["selected_inventory"]["tables"]:
        assert table["effective"] is True
        assert len(table["previous_class_cards_checked"]) == 3
        assert len(table["next_class_cards_issuable"]) == 4
        assert len(table["tray_ids"]) == 2

    assert MAIN["reconciliation"]["first_class_deck"]["complete"] is True
    assert MAIN["reconciliation"]["second_class"]["complete"] is True
    assert len(BRIEF.main_room.issuances) == 8
    assert len(BRIEF.main_room.answer_slips) == 8
    assert all(slip.anonymous for slip in BRIEF.main_room.answer_slips)


def test_recovered_card_matches_original_table_and_card_before_deadline():
    recovery = MAIN["incident"]["recovery"]
    assert recovery["card_id"] == MISSING_CARD
    assert recovery["expected_table"] == "T2"
    assert recovery["scanned_table"] == "T2"
    assert recovery["card_number_match"] is True
    assert recovery["table_match"] is True
    assert recovery["before_deadline"] is True
    assert recovery["found_at"] == "09:52"
    assert recovery["matched_at"] == "09:56"

    assert MAIN["incident"]["initial_hold"]["status"] == "resolved"
    trace = MAIN["traces"]["recovered_legacy_card"]
    assert trace["alerts"][0]["card_id"] == MISSING_CARD
    assert trace["recovery"][0]["recovery_id"] == recovery["recovery_id"]
    assert len(trace["returns"]) == 1


def test_every_main_seat_retains_both_answer_types():
    for tray in BRIEF.main_room.trays.values():
        assert tray.safety.safe is True
        assert tray.safety.forced == {}
        assert tray.safety.possible == {
            "甲": (0, 1),
            "乙": (0, 1),
            "丙": (0, 1),
        }


def test_later_supplement_cannot_rewrite_issued_seat_or_version():
    immutability = MAIN["immutability"]
    assert immutability["snapshot_unchanged"] is True
    assert immutability["blocked_change"] is not None
    assert immutability["roster_r2"]["version"] == "R2"
    assert len(immutability["roster_r2"]["assignments"]) == 9

    issued = BRIEF.main_room.issuances[2]
    assert issued.table_id == "T2"
    assert issued.seat_id == "T2-S1"
    assert issued.roster_version == "R1"
    assert issued.card_version == "v2"

    with pytest.raises(ImmutableRecordError):
        BRIEF.main_room.attempt_material_reassignment(
            issued.issuance_id,
            new_table_id="T9",
            new_seat_id="T9-S1",
            new_version="v9",
            actor_id="REG-01",
            at="10:45",
            reason="repeat attempted retroactive seat/version change",
        )
    assert len(BRIEF.main_room.blocked_changes) >= 2


def test_ta_cannot_perform_desk_signature_and_teacher_cannot_sign_slot4():
    with pytest.raises(AuthorityError):
        BRIEF.missed_room.confirm_table_handover(
            next_class_id="W49-MISS-C2",
            table_id="T2",
            actor_id="TA-01",
            slot=3,
            at="09:59",
            returned_card_ids=["MISS-C1-T2-01", "MISS-C1-T2-02"],
            issuable_card_ids=["MISS-C2-T2-S1-A"],
            tray_ids=["TRAY-MISS-T2-S1"],
        )

    with pytest.raises(AuthorityError):
        BRIEF.main_room.confirm_table_handover(
            next_class_id=C2,
            table_id="T1",
            actor_id="TEACH-01",
            slot=4,
            at="10:46",
            returned_card_ids=["K-W49-C1-T1-01", "K-W49-C1-T1-02", "K-W49-C1-T1-03"],
            issuable_card_ids=BRIEF.main_room.confirmations[C2][0].issuable_card_ids,
            tray_ids=BRIEF.main_room.confirmations[C2][0].tray_ids,
        )


def test_only_one_service_can_be_active_for_a_class():
    with pytest.raises(Exception, match="only one course service is active"):
        BRIEF.main_room.open_handover(
            previous_class_id=C1,
            next_class_id=C2,
            service=SERVICE_SEALED,
            actor_id="ROOM-01",
            at="10:01",
            teacher_id="TEACH-01",
        )


def test_sealed_route_occupies_cabinet_two_slots_and_ta_can_receive():
    sealed = BRIEF.data["sealed_alternative"]
    plan = sealed["plan"]
    assert plan["service"] == SERVICE_SEALED
    assert plan["feasible"] is True
    assert list(plan["cabinet_occupied_slots"]) == [3, 4]
    assert plan["earliest_slot"] == 5
    assert not sealed["inventory"]["missing_card_ids"]
    assert sealed["sealed_handover"]["received"] is True
    assert sealed["desk_confirmations_required"] == 0
    assert BRIEF.sealed_room.confirmations == {}
    assert BRIEF.sealed_room.cabinet.locked is False


def test_incomplete_table_confirmation_blocks_issue_and_reschedules_to_slot5():
    case = BRIEF.data["missed_deadline_case"]
    confirmation = case["confirmation"]
    assert confirmation["effective"] is False
    assert "unresolved missing-card alerts" in confirmation["reason"]
    assert case["issuance_created"] is False
    assert "not effective" in case["issue_blocked"]

    change = case["schedule_change"]
    assert change["from_slot"] == 3
    assert change["to_slot"] == 5
    assert change["authorization"] == "AUTH-MISS-RESCHED-01"
    assert case["current_schedule"]["planned_slot"] == 5
    assert case["current_schedule"]["status"] == "rescheduled"
    assert any(hold["status"] == "open" for hold in case["open_holds"])


def test_swapped_mailed_correction_blocks_composition_leak():
    case = BRIEF.data["correction_swap_case"]
    assert case["original_correction_tray_safe"] is True
    assert case["blocked_report"]["safe"] is False
    assert case["blocked_report"]["forced"] == {"丙": 0}
    assert case["issuances_after_block"] == 0
    assert len(BRIEF.swap_room.issuances) == 0
    assert len(BRIEF.swap_room.blocked_trays) == 1

    with pytest.raises(TraySafetyError) as exc_info:
        BRIEF.swap_room.prepare_tray(
            week="W49-SWAP",
            class_id="W49-SWAP-C",
            table_id="T3",
            seat_id="T3-S1",
            student_id="STU-SWAP",
            material_ids=["SWAP-BAD-CUR-N1", "SWAP-BAD-CORR-F1"],
            editor_id="EDIT-01",
            at="09:48",
            tray_id="TRAY-SWAP-BAD-RETRY",
        )
    assert exc_info.value.report.forced == {"丙": 0}


def test_moving_student_to_legacy_card_table_invalidates_old_review():
    case = BRIEF.data["roster_move_case"]
    assert case["old_t1_tray_safe"] is True
    assert case["blocked_report"]["forced"] == {"丙": 0}
    assert case["stale_review_did_not_authorize"] is True
    assert len(BRIEF.move_room.issuances) == 0
    assert case["remediation"]["safe"] is True
    assert case["remediation"]["visible_materials_after_quarantine"] == ["MOVE-T2-C2-N1"]

    tray = BRIEF.move_room.trays[case["remediation"]["new_tray_id"]]
    assert tray.safety.safe is True
    assert "OLD-W49-C1-T2-09" in BRIEF.move_room.quarantined


def test_new_week_class_and_cards_run_full_traceable_flow():
    normal = BRIEF.data["normal_class_case"]
    assert normal["week"] == "W50"
    assert normal["class_id"] == "W50-C01"
    assert normal["card_version"] == "v1"
    assert normal["reconciliation"]["complete"] is True
    assert normal["reconciliation"]["unique_issued_count"] == 8
    assert normal["reconciliation"]["returned_count"] == 8

    trace = normal["trace_example"]
    assert trace["card"]["card_id"] == "N50-T2-S1-A"
    assert trace["issuance_id"].startswith("ISS-")
    assert trace["answer_slip_id"].startswith("ANS-")
    assert trace["return_id"].startswith("RET-")
    assert normal["json_snapshot_roundtrip_parseable"] is True


def test_brief_data_is_json_serializable_and_events_are_signed():
    encoded = json.dumps(BRIEF.data, ensure_ascii=False)
    assert "K-W49-C1-T2-03" in encoded
    assert "shared_counter" in encoded

    for room in (
        BRIEF.main_room,
        BRIEF.sealed_room,
        BRIEF.missed_room,
        BRIEF.swap_room,
        BRIEF.move_room,
        BRIEF.normal_room,
    ):
        assert room.events
        assert all(event.signature for event in room.events)
