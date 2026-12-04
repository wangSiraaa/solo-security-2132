"""Canonical training-room handover brief.

This module turns the shift handover story into executable evidence.  The main
run selects exactly one active course service: ``shared_counter``.  The sealed
cabinet route is run in a separate room only as a timing/authority comparison;
the missed-deadline, correction-swap, stale-roster and normal-class cases are
independent fixtures.

All timestamps are deterministic wall-clock strings on the same grid used by
:class:`privacy_desk.training.TrainingRoom`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .model import Constraint, WeekConfig
from .training import (
    ROLE_DUTY,
    ROLE_EDITOR,
    ROLE_MANAGER,
    ROLE_TA,
    ROLE_TEACHER,
    SERVICE_SEALED,
    SERVICE_SHARED,
    SOURCE_BORROWED,
    SOURCE_CORRECTION,
    SOURCE_LEGACY,
    SOURCE_PUBLISHED,
    BlockedChange,
    Card,
    CardTray,
    HandoverNotReady,
    HandoverPlan,
    ImmutableRecordError,
    Person,
    RecoveryMatch,
    SeatAssignment,
    TableConfirmation,
    TableLayout,
    TrainingRoom,
    TraySafetyError,
    make_card,
)

WEEK = "W49"
C1 = "W49-C1"
C2 = "W49-C2"
DECK_C1 = "DECK-W49-C1-v1"
DECK_C2 = "DECK-W49-C2-v2"
MISSING_CARD = "K-W49-C1-T2-03"
DEADLINE = "10:00"

HOUSEHOLDS = ("甲", "乙", "丙")
NORTH = ("甲", "乙")
FLOOR = ("甲", "乙", "丙")


def week_config(week_id: str = WEEK) -> WeekConfig:
    return WeekConfig(
        week_id=week_id,
        households=HOUSEHOLDS,
        groups={"北翼": NORTH, "整层": FLOOR},
        protected=HOUSEHOLDS,
    )


# -- reusable public constraints ------------------------------------------

def north_exact_one() -> Constraint:
    return Constraint.exact(NORTH, 1, label="北翼合成报告 exact=1")


def floor_exact_one() -> Constraint:
    return Constraint.exact(FLOOR, 1, label="整层合成报告 exact=1")


def north_blank_range() -> Constraint:
    return Constraint.range(NORTH, 0, 2, label="北翼全范围 [0,2]")


def floor_range_1_2() -> Constraint:
    return Constraint.range(FLOOR, 1, 2, label="整层区间 [1,2]")


def floor_range_0_2_correction() -> Constraint:
    return Constraint.range(FLOOR, 0, 2, label="本周已寄更正：整层 [0,2]")


def north_range_0_1_borrowed() -> Constraint:
    return Constraint.range(NORTH, 0, 1, label="本周先前合法借入：北翼 [0,1]")


@dataclass
class Section:
    key: str
    title: str
    lines: List[str] = field(default_factory=list)
    data: Dict[str, Any] = field(default_factory=dict)
    room: Optional[TrainingRoom] = None


@dataclass
class TrainingBrief:
    answer: str
    selected_service: str
    lines: List[str]
    data: Dict[str, Any]
    main_room: TrainingRoom
    sealed_room: TrainingRoom
    missed_room: TrainingRoom
    swap_room: TrainingRoom
    move_room: TrainingRoom
    normal_room: TrainingRoom

    def render(self) -> str:
        return "\n".join(self.lines)


def _people(room: TrainingRoom) -> Dict[str, Person]:
    people = {
        "EDIT-01": Person("EDIT-01", "课程编辑-何", (ROLE_EDITOR,)),
        "DUTY-01": Person("DUTY-01", "值班人-林", (ROLE_DUTY,)),
        "TEACH-01": Person("TEACH-01", "周老师", (ROLE_TEACHER,)),
        "TA-01": Person("TA-01", "助教-陈", (ROLE_TA,)),
        "ROOM-01": Person("ROOM-01", "训练室管理员", (ROLE_MANAGER,)),
        "REG-01": Person("REG-01", "登记员", (ROLE_EDITOR,)),
    }
    for person in people.values():
        room.register_person(person)
    return people


def _four_tables(room: TrainingRoom) -> None:
    room.set_layout(
        [
            TableLayout(table_id=f"T{i}", seat_ids=(f"T{i}-S1", f"T{i}-S2", f"T{i}-S3", f"T{i}-S4"))
            for i in range(1, 5)
        ]
    )


def _deck_reconciliation(room: TrainingRoom, class_id: str, deck_id: str) -> Dict[str, Any]:
    deck = room.decks[deck_id]
    returned: set[str] = set()
    batches = 0
    for record in room.returns:
        if record.class_id == class_id:
            returned.update(record.card_ids)
            batches += 1
    outstanding = [cid for cid in deck.card_ids if cid not in returned]
    return {
        "class_id": class_id,
        "deck_id": deck_id,
        "manifest_count": len(deck.card_ids),
        "return_batches": batches,
        "returned_count": len([cid for cid in deck.card_ids if cid in returned]),
        "outstanding_card_ids": outstanding,
        "complete": not outstanding,
    }


def _brief_data_safe(report: Any) -> Dict[str, Any]:
    return report.to_dict()


# -- main selected shared-counter run --------------------------------------

def _main_section() -> Section:
    room = TrainingRoom("TR-01", week_config(WEEK))
    _people(room)
    _four_tables(room)

    room.register_review(
        review_id="REV-W49-C2-v2",
        week=WEEK,
        class_id=C2,
        roster_version="R1",
        card_version="v2",
        approved_at="08:30",
        reviewer_id="EDIT-01",
        note="旧审版只覆盖原课程清单、原座位和当时材料；不能替代本次座位可见性复核",
    )

    assignments = [
        # STU-01/02 at T1, STU-03/04 at T2, ... STU-07/08 at T4.
        # The formula below keeps each student on the first two seats of a table.
        SeatAssignment(
            student_id=f"STU-{i:02d}",
            table_id=f"T{(i - 1) // 2 + 1}",
            seat_id=f"T{(i - 1) // 2 + 1}-S{(i - 1) % 2 + 1}",
        )
        for i in range(1, 9)
    ]
    room.create_roster(
        week=WEEK,
        class_id=C2,
        assignments=assignments,
        version="R1",
        at="08:20",
        reason="课程清单与座位布局（8名学员，每桌前两席）",
        actor_id="EDIT-01",
    )

    n1 = north_exact_one()
    f1 = floor_exact_one()
    nr02 = north_blank_range()
    fr12 = floor_range_1_2()
    fr02 = floor_range_0_2_correction()
    nr01 = north_range_0_1_borrowed()

    # First class deck: 3 cards per table, 12 total. T2-03 is the missing card.
    c1_by_table: Dict[str, List[str]] = {f"T{i}": [] for i in range(1, 5)}
    all_c1: List[str] = []
    c1_constraints = (n1, f1, fr12)
    for table_index in range(1, 5):
        table = f"T{table_index}"
        for card_index, constraint in enumerate(c1_constraints, start=1):
            card_id = f"K-W49-C1-{table}-{card_index:02d}"
            card = make_card(
                card_id=card_id,
                week=WEEK,
                deck_id=DECK_C1,
                version="v1",
                constraint=constraint,
                source_type=SOURCE_PUBLISHED,
                source_ref=f"RPT-W49-C1-{table}-{card_index:02d}",
                assigned_table=table,
            )
            room.register_card(card)
            c1_by_table[table].append(card_id)
            all_c1.append(card_id)
    room.add_deck(deck_id=DECK_C1, week=WEEK, class_id=C1, version="v1", card_ids=all_c1)

    # Initial post-class returns: every C1 card except the unresolved T2 card.
    for table in (f"T{i}" for i in range(1, 5)):
        returned_now = [cid for cid in c1_by_table[table] if cid != MISSING_CARD]
        room.record_card_returns(
            week=WEEK,
            class_id=C1,
            table_id=table,
            card_ids=returned_now,
            actor_id="DUTY-01",
            at="09:40",
            location="CAB-01/返柜堆",
        )

    # Second-class seat trays.  No seat receives the two composing exact counts
    # N=1 and F=1 together; correction/borrowed constraints are included.
    tray_specs: List[Dict[str, Any]] = [
        {
            "table": "T1", "seat": "T1-S1", "student": "STU-01", "tray_id": "TRAY-W49-C2-T1-S1",
            "cards": [
                ("C2-W49-T1-S1-A", n1, "published_report", "RPT-W49-N-01"),
                ("C2-W49-T1-S1-B", fr02, "correction", "CORR-W49-01"),
            ],
        },
        {
            "table": "T1", "seat": "T1-S2", "student": "STU-02", "tray_id": "TRAY-W49-C2-T1-S2",
            "cards": [
                ("C2-W49-T1-S2-A", f1, "published_report", "RPT-W49-F-01"),
                ("C2-W49-T1-S2-B", nr01, "borrowed_material", "BORROW-W49-N-01"),
            ],
        },
        {
            "table": "T2", "seat": "T2-S1", "student": "STU-03", "tray_id": "TRAY-W49-C2-T2-S1",
            "cards": [
                ("C2-W49-T2-S1-A", n1, "published_report", "RPT-W49-N-02"),
                ("C2-W49-T2-S1-B", fr12, "published_report", "RPT-W49-F-R12-02"),
            ],
        },
        {
            "table": "T2", "seat": "T2-S2", "student": "STU-04", "tray_id": "TRAY-W49-C2-T2-S2",
            "cards": [
                ("C2-W49-T2-S2-A", nr02, "published_report", "RPT-W49-N-BLANK"),
                ("C2-W49-T2-S2-B", fr12, "published_report", "RPT-W49-F-R12-03"),
            ],
        },
        {
            "table": "T3", "seat": "T3-S1", "student": "STU-05", "tray_id": "TRAY-W49-C2-T3-S1",
            "cards": [
                ("C2-W49-T3-S1-A", f1, "published_report", "RPT-W49-F-02"),
                ("C2-W49-T3-S1-B", fr02, "correction", "CORR-W49-02"),
            ],
        },
        {
            "table": "T3", "seat": "T3-S2", "student": "STU-06", "tray_id": "TRAY-W49-C2-T3-S2",
            "cards": [
                ("C2-W49-T3-S2-A", n1, "published_report", "RPT-W49-N-03"),
                ("C2-W49-T3-S2-B", nr01, "borrowed_material", "BORROW-W49-N-02"),
            ],
        },
        {
            "table": "T4", "seat": "T4-S1", "student": "STU-07", "tray_id": "TRAY-W49-C2-T4-S1",
            "cards": [
                ("C2-W49-T4-S1-A", nr01, "borrowed_material", "BORROW-W49-N-03"),
                ("C2-W49-T4-S1-B", fr12, "published_report", "RPT-W49-F-R12-04"),
            ],
        },
        {
            "table": "T4", "seat": "T4-S2", "student": "STU-08", "tray_id": "TRAY-W49-C2-T4-S2",
            "cards": [
                ("C2-W49-T4-S2-A", n1, "published_report", "RPT-W49-N-04"),
                ("C2-W49-T4-S2-B", nr02, "published_report", "RPT-W49-N-BLANK-02"),
            ],
        },
    ]

    c2_by_table: Dict[str, List[str]] = {f"T{i}": [] for i in range(1, 5)}
    all_c2: List[str] = []
    trays: List[CardTray] = []
    for spec in tray_specs:
        material_ids: List[str] = []
        for card_id, constraint, source_type, source_ref in spec["cards"]:
            card = make_card(
                card_id=card_id,
                week=WEEK,
                deck_id=DECK_C2,
                version="v2",
                constraint=constraint,
                source_type=source_type,
                source_ref=source_ref,
                assigned_table=spec["table"],
                assigned_seat=spec["seat"],
            )
            room.register_card(card)
            material_ids.append(card_id)
            all_c2.append(card_id)
            c2_by_table[spec["table"]].append(card_id)
        tray = room.prepare_tray(
            week=WEEK,
            class_id=C2,
            table_id=spec["table"],
            seat_id=spec["seat"],
            student_id=spec["student"],
            material_ids=material_ids,
            editor_id="EDIT-01",
            at="09:46",
            roster_version="R1",
            review_id="REV-W49-C2-v2",
            tray_id=spec["tray_id"],
        )
        trays.append(tray)
    room.add_deck(deck_id=DECK_C2, week=WEEK, class_id=C2, version="v2", card_ids=all_c2)

    room.schedule_class(week=WEEK, class_id=C2, planned_slot=3, at="09:48", actor_id="ROOM-01")

    # Slot 3 begins with the outstanding previous-class alert.
    alert, initial_hold = room.open_missing_alert(
        week=WEEK,
        class_id=C1,
        card_id=MISSING_CARD,
        table_id="T2",
        at="09:50",
        slot=3,
        actor_id="DUTY-01",
    )
    room.open_handover(
        previous_class_id=C1,
        next_class_id=C2,
        service=SERVICE_SHARED,
        actor_id="ROOM-01",
        at="09:50",
        teacher_id="TEACH-01",
        previous_deck_id=DECK_C1,
        next_deck_id=DECK_C2,
        start_slot=3,
    )

    shared_plan = room.handover_plan(
        next_class_id=C2,
        previous_class_id=C1,
        service=SERVICE_SHARED,
        teacher_id="TEACH-01",
        ta_id="TA-01",
        start_slot=3,
    )
    sealed_plan = room.handover_plan(
        next_class_id=C2,
        previous_class_id=C1,
        service=SERVICE_SEALED,
        teacher_id="TEACH-01",
        ta_id="TA-01",
        start_slot=3,
    )

    finding = room.record_return_pile_finding(
        alert_id=alert.alert_id,
        found_at="09:52",
        location="返柜堆/RP-02",
        scanned_card_id=MISSING_CARD,
        scanned_table="T2",
        actor_id="DUTY-01",
    )
    recovery = room.match_recovery(
        finding.finding_id,
        matched_at="09:56",
        actor_id="DUTY-01",
        deadline=DEADLINE,
    )
    room.record_card_returns(
        week=WEEK,
        class_id=C1,
        table_id="T2",
        card_ids=[MISSING_CARD],
        actor_id="DUTY-01",
        at="09:56",
        location="CAB-01/返柜堆-RP-02",
    )

    confirmation_times = {"T1": "09:57", "T2": "09:58", "T3": "09:59", "T4": "09:59"}
    confirmations: Dict[str, TableConfirmation] = {}
    for table in ("T1", "T2", "T3", "T4"):
        table_tray_ids = [t.tray_id for t in trays if t.table_id == table]
        confirmation = room.confirm_table_handover(
            next_class_id=C2,
            table_id=table,
            actor_id="TEACH-01",
            slot=3,
            at=confirmation_times[table],
            returned_card_ids=c1_by_table[table],
            issuable_card_ids=c2_by_table[table],
            tray_ids=table_tray_ids,
            recovery_ids=[recovery.recovery_id] if table == "T2" else [],
            cutoff=DEADLINE,
        )
        confirmations[table] = confirmation

    issuances = []
    for tray in trays:
        issuance = room.issue_seat_cards(
            week=WEEK,
            class_id=C2,
            table_id=tray.table_id,
            seat_id=tray.seat_id,
            actor_id="TEACH-01",
            at="10:00",
            tray_id=tray.tray_id,
            confirmation_id=confirmations[tray.table_id].confirmation_id,
            slot=3,
        )
        issuances.append(issuance)

    answer_slips = []
    for index, tray in enumerate(trays, start=1):
        responses = {card_id: (index + offset) % 2 for offset, card_id in enumerate(tray.material_ids)}
        slip = room.record_answer_slip(
            week=WEEK,
            class_id=C2,
            table_id=tray.table_id,
            seat_id=tray.seat_id,
            card_ids=tray.material_ids,
            responses=responses,
            submitted_at="10:28",
        )
        answer_slips.append(slip)

    for table in ("T1", "T2", "T3", "T4"):
        room.record_card_returns(
            week=WEEK,
            class_id=C2,
            table_id=table,
            card_ids=c2_by_table[table],
            actor_id="TA-01",
            at="10:34",
            location=f"CAB-01/CELL-{table}",
            condition="used cards returned after anonymous submission",
        )

    c1_reconciliation = _deck_reconciliation(room, C1, DECK_C1)
    c2_reconciliation = room.reconcile_class(C2)

    blocked_reassignment: Optional[BlockedChange] = None
    blocked_message = ""
    try:
        room.attempt_material_reassignment(
            issuances[2].issuance_id,
            new_table_id="T9",
            new_seat_id="T9-S1",
            new_version="v9",
            actor_id="REG-01",
            at="10:40",
            reason="随后一次补登记试图把已领材料改成别的座位和别的版",
        )
    except ImmutableRecordError as exc:
        blocked_message = str(exc)
        blocked_reassignment = room.blocked_changes[-1]

    roster_r2 = room.supplement_roster(
        week=WEEK,
        class_id=C2,
        changes=[SeatAssignment(
            student_id="STU-09", table_id="T4", seat_id="T4-S3"
        )],
        version="R2",
        at="10:42",
        reason="课后补登记新增学员；只追加新 roster 版本，不改已领卡片快照",
        actor_id="EDIT-01",
    )
    snapshot_issuance = issuances[2]
    snapshot_unchanged = (
        room.issuances[2].issuance_id == snapshot_issuance.issuance_id
        and room.issuances[2].table_id == snapshot_issuance.table_id == "T2"
        and room.issuances[2].seat_id == snapshot_issuance.seat_id == "T2-S1"
        and room.issuances[2].roster_version == "R1"
        and room.issuances[2].card_version == "v2"
    )

    trace_missing = room.trace_card(MISSING_CARD)
    trace_current = room.trace_card("C2-W49-T2-S1-A")

    decision = {
        "question": "前一班留下题卡，下一班还能照原计划开课吗？",
        "answer": "不能无条件照旧；在漏卡于发卡截止前真实找回并核对、且每座材料联合约束仍安全后，可改用第3格共用柜台逐桌签发，第二班实际于10:00领卡、10:28交匿名回条、10:34返柜。",
        "can_start": True,
        "selected_service": SERVICE_SHARED,
        "only_one_active_service": C2 in room.handovers and room.handovers[C2].service == SERVICE_SHARED,
        "planned_priority_slots": [3, 4],
        "makeup_slot": 5,
        "actual_issue_at": "10:00",
        "actual_answer_submitted_at": "10:28",
        "actual_cards_returned_at": "10:34",
        "recovery": recovery.to_dict(),
        "initial_hold_id": initial_hold.hold_id,
        "initial_hold_resolved": initial_hold.status == "resolved",
        "deadline": DEADLINE,
    }

    selected_inventory = {
        "service": SERVICE_SHARED,
        "counting_rule": "不做整套连续两格清点；由第3格当值教师逐桌确认实际收回与可发卡片",
        "tables": [
            {
                "table": table,
                "confirmation_id": confirmations[table].confirmation_id,
                "signed_at": confirmations[table].at,
                "actor_id": confirmations[table].actor_id,
                "effective": confirmations[table].effective,
                "previous_class_cards_checked": list(confirmations[table].returned_card_ids),
                "next_class_cards_issuable": list(confirmations[table].issuable_card_ids),
                "tray_ids": list(confirmations[table].tray_ids),
                "recovery_ids": list(confirmations[table].recovery_ids),
                "reason": confirmations[table].reason,
            }
            for table in ("T1", "T2", "T3", "T4")
        ],
        "totals": {
            "previous_manifest_cards": len(all_c1),
            "previous_confirmed_returned": sum(
                len(confirmations[table].returned_card_ids) for table in confirmations
            ),
            "recovered_before_deadline": 1,
            "next_manifest_cards": len(all_c2),
            "next_confirmed_issuable": len(all_c2),
            "actually_issued_seat_batches": len(issuances),
            "actually_issued_cards": sum(len(i.card_ids) for i in issuances),
            "anonymous_answer_slips": len(answer_slips),
        },
    }

    data = {
        "decision": decision,
        "shared_plan": shared_plan.to_dict(),
        "sealed_comparison_plan": sealed_plan.to_dict(),
        "incident": {
            "alert": alert.to_dict(),
            "initial_hold": initial_hold.to_dict(),
            "finding": finding.to_dict(),
            "recovery": recovery.to_dict(),
        },
        "selected_inventory": selected_inventory,
        "timeline": [
            {"at": "09:40", "event": "第一班11张卡已返；T2-03漏交告警尚未登记"},
            {"at": "09:50", "event": "第3格开始，登记 K-W49-C1-T2-03 漏交并挂起 T2 交接"},
            {"at": "09:52", "event": "值班人在返柜堆/RP-02找到该卡"},
            {"at": "09:56", "event": "扫描卡号与原桌T2全部对上，早于10:00截止；告警/挂起解除并补记返还"},
            {"at": "09:57-09:59", "event": "周老师逐桌完成有效确认并签名"},
            {"at": "10:00", "event": "8个座位实际领到第二班卡盘"},
            {"at": "10:28", "event": "8份可查匿名作答回条提交"},
            {"at": "10:34", "event": "第二班16张卡全部返柜"},
            {"at": "10:40", "event": "补登记试图改已领卡座位/版本，被不可变记录拦截"},
            {"at": "10:42", "event": "追加R2 roster版本（新增STU-09），原领用快照仍为T2-S1/R1/v2"},
        ],
        "reconciliation": {"first_class_deck": c1_reconciliation, "second_class": c2_reconciliation},
        "immutability": {
            "blocked_message": blocked_message,
            "blocked_change": blocked_reassignment.to_dict() if blocked_reassignment else None,
            "roster_r2": roster_r2.to_dict(),
            "unchanged_issuance_id": snapshot_issuance.issuance_id,
            "snapshot_unchanged": snapshot_unchanged,
        },
        "traces": {
            "recovered_legacy_card": trace_missing,
            "current_t2_card": trace_current,
        },
        "room_audit": room.audit_summary(),
    }

    lines = [
        "【主案｜只启用 shared_counter 一种课务服务】",
        f"结论：{decision['answer']}",
        f"选择服务：{SERVICE_SHARED}；第二班实际领卡 {decision['actual_issue_at']}，"
        f"交卷 {decision['actual_answer_submitted_at']}，返柜 {decision['actual_cards_returned_at']}。",
        "",
        "两种交接路径的排期核算：",
        f"  - 共用柜台：{shared_plan.feasible=}，最早第{shared_plan.earliest_slot}格；"
        "教师第3格可用，漏卡可在截止前闭环。",
        f"  - 一班一柜封存：{sealed_plan.feasible=}，整套清点占用第"
        f"{sealed_plan.cabinet_occupied_slots[0]}-{sealed_plan.cabinet_occupied_slots[1]}格，"
        f"最早第{sealed_plan.earliest_slot}格；助教可接封存柜但不能代逐桌签认。",
        "",
        "漏卡闭环证据：",
        f"  - 告警 {alert.alert_id}：{alert.card_id} / 原桌 {alert.table_id} / {alert.opened_at}",
        f"  - 找到 {finding.finding_id}：{finding.found_at} @ {finding.location}，扫描 "
        f"{finding.scanned_card_id}@{finding.scanned_table}",
        f"  - 核对 {recovery.recovery_id}：卡号匹配={recovery.card_number_match}，"
        f"原桌匹配={recovery.table_match}，截止前={recovery.before_deadline}，{recovery.matched_at}",
        f"  - 挂起 {initial_hold.hold_id} 状态={initial_hold.status}；{initial_hold.resolution}",
        "",
        "所选服务下实际清点/签发（不是笼统整套数）：",
    ]
    for item in selected_inventory["tables"]:
        lines.append(
            f"  - {item['table']}: {item['confirmation_id']} @ {item['signed_at']} "
            f"effective={item['effective']}；收回C1 {len(item['previous_class_cards_checked'])}张；"
            f"可发C2 {len(item['next_class_cards_issuable'])}张；trays={len(item['tray_ids'])}；"
            f"recovery={item['recovery_ids']}"
        )
    lines.extend(
        [
            "",
            f"对账：C1清单 {c1_reconciliation['manifest_count']}张，实际返还 "
            f"{c1_reconciliation['returned_count']}张，complete={c1_reconciliation['complete']}",
            f"C2领用 {c2_reconciliation['unique_issued_count']}张，返还 "
            f"{c2_reconciliation['returned_count']}张，complete={c2_reconciliation['complete']}",
            f"匿名回条：{len(answer_slips)}份，均按座位token关联，不记录学生身份。",
            "",
            "不可变补登记：",
            f"  - 拦截尝试：{blocked_message}",
            f"  - R2已追加：{roster_r2.version}，{len(roster_r2.assignments)}条 assignment；"
            f"原 {snapshot_issuance.issuance_id} 仍为 "
            f"{snapshot_issuance.table_id}/{snapshot_issuance.seat_id} "
            f"roster={snapshot_issuance.roster_version} version={snapshot_issuance.card_version}，"
            f"unchanged={snapshot_unchanged}",
            "",
            "追溯示例：",
            f"  - 找回卡 {MISSING_CARD} -> alert/recovery/return/trace 可查："
            f"{len(trace_missing['alerts'])} alert, {len(trace_missing['recovery'])} recovery, "
            f"{len(trace_missing['returns'])} return",
            f"  - 当前卡 C2-W49-T2-S1-A -> tray "
            f"{trace_current['trays'][0]['tray_id'] if trace_current['trays'] else '-'}，"
            f"issuance {trace_current['issuances'][0]['issuance_id'] if trace_current['issuances'] else '-'}，"
            f"answer {trace_current['answer_slips'][0]['slip_id'] if trace_current['answer_slips'] else '-'}，"
            f"return {trace_current['returns'][0]['return_id'] if trace_current['returns'] else '-'}",
        ]
    )
    return Section(key="main_shared", title="主案：第3格共用柜台逐桌交接并完成C2", lines=lines, data=data, room=room)


# -- sealed comparison ------------------------------------------------------

def _sealed_section() -> Section:
    room = TrainingRoom("TR-SEAL", week_config("W49-SEAL"))
    people = _people(room)
    room.set_layout([TableLayout("T1", ("T1-S1", "T1-S2")), TableLayout("T2", ("T2-S1", "T2-S2"))])
    class_id = "W49-SEAL-C1"
    deck_id = f"DECK-{class_id}-v1"
    card_ids: List[str] = []
    for i in range(1, 13):
        table = [f"T{t}" for t in range(1, 5)][(i - 1) % 4]
        card_id = f"K-SEAL-C1-{i:02d}"
        room.register_card(
            make_card(
                card_id=card_id,
                week="W49-SEAL",
                deck_id=deck_id,
                version="v1",
                constraint=(north_exact_one(), floor_exact_one(), floor_range_1_2())[i % 3],
                source_type=SOURCE_PUBLISHED,
                source_ref=f"RPT-SEAL-{i:02d}",
                assigned_table=table,
            )
        )
        card_ids.append(card_id)
    room.add_deck(deck_id=deck_id, week="W49-SEAL", class_id=class_id, version="v1", card_ids=card_ids)

    plan = room.handover_plan(
        next_class_id="W49-SEAL-C2",
        previous_class_id=class_id,
        service=SERVICE_SEALED,
        teacher_id="TEACH-01",
        ta_id="TA-01",
        start_slot=3,
    )
    room.open_handover(
        previous_class_id=class_id,
        next_class_id="W49-SEAL-C2",
        service=SERVICE_SEALED,
        actor_id="ROOM-01",
        at="09:46",
        teacher_id="TEACH-01",
        previous_deck_id=deck_id,
    )
    inventory = room.start_sealed_inventory(previous_class_id=class_id, actor_id="TA-01", at="09:50", start_slot=3)
    sealed = room.complete_sealed_inventory(
        inventory.inventory_id,
        counted_card_ids=card_ids,
        actor_id="TA-01",
        at="11:20",
        slot=4,
        receiver_id="TA-01",
    )
    received = room.receive_sealed_cabinet(sealed.seal_id, receiver_id="TA-01", at="11:25")
    data = {
        "plan": plan.to_dict(),
        "inventory": room.inventories[inventory.inventory_id].to_dict(),
        "sealed_handover": received.to_dict(),
        "desk_confirmations_required": 0,
        "ta_received_sealed_cabinet": received.received,
        "earliest_next_class_slot": plan.earliest_slot,
        "active_service_in_this_comparison_room": SERVICE_SEALED,
    }
    lines = [
        "【对照路径｜独立房间执行封存柜，不与主案同时启用】",
        f"计划可行={plan.feasible}；唯一柜占用第{plan.cabinet_occupied_slots[0]}-{plan.cabinet_occupied_slots[1]}格；"
        f"最早第二班第{plan.earliest_slot}格。",
        f"整套清点 {len(card_ids)} 张，缺失 {len(room.inventories[inventory.inventory_id].missing_card_ids)} 张；"
        f"封条 {received.seal_id} @ {received.sealed_at}（第4格）。",
        f"助教 {received.receiver_id} @ {received.received_at} 验封接收={received.received}；"
        "全程没有、也不能由助教代做逐桌教师签认。",
        "结论：封存路径合规但晚于第3格优先窗口；本故事的找回证据使共用柜台路径更早开课。",
    ]
    return Section(key="sealed_comparison", title="对照：一班一柜封存需连续两格", lines=lines, data=data, room=room)


def _missed_deadline_section() -> Section:
    room = TrainingRoom("TR-MISS", week_config(WEEK))
    _people(room)
    room.set_layout([TableLayout("T2", ("T2-S1", "T2-S2"))])
    class_id = "W49-MISS-C2"
    prev_class = "W49-MISS-C1"
    prev_deck = "DECK-W49-MISS-C1-v1"
    next_deck = "DECK-W49-MISS-C2-v1"

    room.create_roster(
        week=WEEK,
        class_id=class_id,
        assignments=[SeatAssignment("STU-M", "T2", "T2-S1")],
        version="R1",
        at="08:20",
        reason="漏确认反例清单",
        actor_id="EDIT-01",
    )
    prev_ids = ["MISS-C1-T2-01", "MISS-C1-T2-02", "MISS-C1-T2-03"]
    for i, cid in enumerate(prev_ids, start=1):
        room.register_card(
            make_card(card_id=cid, week=WEEK, deck_id=prev_deck, version="v1",
                     constraint=(north_exact_one(), floor_range_1_2(), north_blank_range())[i - 1],
                     source_type=SOURCE_PUBLISHED, source_ref=f"RPT-MISS-{i}", assigned_table="T2")
        )
    room.add_deck(deck_id=prev_deck, week=WEEK, class_id=prev_class, version="v1", card_ids=prev_ids)
    room.record_card_returns(week=WEEK, class_id=prev_class, table_id="T2",
                             card_ids=prev_ids[:2], actor_id="DUTY-01", at="09:40")

    current_id = "MISS-C2-T2-S1-A"
    room.register_card(make_card(card_id=current_id, week=WEEK, deck_id=next_deck, version="v1",
                                 constraint=north_exact_one(), source_type=SOURCE_PUBLISHED,
                                 source_ref="RPT-MISS-C2-N", assigned_table="T2", assigned_seat="T2-S1"))
    room.add_deck(deck_id=next_deck, week=WEEK, class_id=class_id, version="v1", card_ids=[current_id])
    tray = room.prepare_tray(week=WEEK, class_id=class_id, table_id="T2", seat_id="T2-S1",
                             student_id="STU-M", material_ids=[current_id], editor_id="EDIT-01",
                             at="09:46", tray_id="TRAY-MISS-T2-S1")
    room.schedule_class(week=WEEK, class_id=class_id, planned_slot=3, at="09:48", actor_id="ROOM-01")
    alert, _hold = room.open_missing_alert(week=WEEK, class_id=prev_class, card_id=prev_ids[2],
                                          table_id="T2", at="09:50", slot=3, actor_id="DUTY-01")
    room.open_handover(previous_class_id=prev_class, next_class_id=class_id, service=SERVICE_SHARED,
                       actor_id="ROOM-01", at="09:50", teacher_id="TEACH-01",
                       previous_deck_id=prev_deck, next_deck_id=next_deck)
    confirmation = room.confirm_table_handover(
        next_class_id=class_id, table_id="T2", actor_id="TEACH-01", slot=3, at="09:59",
        returned_card_ids=prev_ids[:2], issuable_card_ids=[current_id], tray_ids=[tray.tray_id],
        cutoff=DEADLINE,
    )
    issue_error = ""
    issuance = None
    try:
        issuance = room.issue_seat_cards(
            week=WEEK, class_id=class_id, table_id="T2", seat_id="T2-S1", actor_id="TEACH-01",
            at="10:00", tray_id=tray.tray_id, confirmation_id=confirmation.confirmation_id, slot=3,
        )
    except HandoverNotReady as exc:
        issue_error = str(exc)
    change = room.reschedule_class(
        class_id=class_id, to_slot=5,
        reason="T2缺少有效逐桌确认，且漏卡未在第3格发卡截止前匹配；本桌不得直接接手，按场地允许改第5格补课",
        actor_id="TEACH-01", at="09:59", authorization="AUTH-MISS-RESCHED-01", from_slot=3,
    )
    data = {
        "alert": alert.to_dict(),
        "confirmation": confirmation.to_dict(),
        "issue_blocked": issue_error,
        "issuance_created": issuance is not None,
        "schedule_change": change.to_dict(),
        "current_schedule": room.schedules[class_id].to_dict(),
        "open_holds": [h.to_dict() for h in room.holds if h.status == "open"],
    }
    lines = [
        "【反例｜漏卡未在截止前闭环：挂起并改课有据】",
        f"逐桌确认 {confirmation.confirmation_id} effective={confirmation.effective}",
        f"原因：{confirmation.reason}",
        f"发卡被挡：{issue_error}",
        f"改课记录 {change.change_id}: 第{change.from_slot}格 -> 第{change.to_slot}格；授权 {change.authorization}",
        f"当前排期状态={room.schedules[class_id].status}，仍有 {len(data['open_holds'])} 个open hold。",
        "规则落点：少一个有效确认，本桌不能直接接手；不能用助教身份或旧验收替代教师逐桌签认。",
    ]
    return Section(key="missed_deadline", title="反例：无效确认 -> 挂起 -> 第5格改课", lines=lines, data=data, room=room)


def _correction_swap_section() -> Section:
    cfg = week_config("W49-SWAP")
    safe_room = TrainingRoom("TR-SWAP-SAFE", cfg)
    _people(safe_room)
    safe_room.set_layout([TableLayout("T3", ("T3-S1", "T3-S2"))])
    safe_room.create_roster(week="W49-SWAP", class_id="W49-SWAP-C",
                            assignments=[SeatAssignment("STU-SWAP", "T3", "T3-S1")],
                            version="R1", at="08:20", reason="更正换版安全基线", actor_id="EDIT-01")
    safe_current = "SWAP-CUR-N1"
    safe_correction = "SWAP-CORR-RANGE"
    safe_room.register_card(make_card(card_id=safe_current, week="W49-SWAP", deck_id="DECK-SWAP-v1", version="v1",
                                      constraint=north_exact_one(), source_type=SOURCE_PUBLISHED,
                                      source_ref="RPT-SWAP-N", assigned_table="T3", assigned_seat="T3-S1"))
    safe_room.register_card(make_card(card_id=safe_correction, week="W49-SWAP", deck_id="DECK-SWAP-CORR-v1", version="v1",
                                      constraint=floor_range_0_2_correction(), source_type=SOURCE_CORRECTION,
                                      source_ref="CORR-SWAP-ORIG-RANGE", assigned_table="T3", assigned_seat="T3-S1"))
    safe_tray = safe_room.prepare_tray(
        week="W49-SWAP", class_id="W49-SWAP-C", table_id="T3", seat_id="T3-S1", student_id="STU-SWAP",
        material_ids=[safe_current, safe_correction], editor_id="EDIT-01", at="09:46", tray_id="TRAY-SWAP-SAFE",
    )

    room = TrainingRoom("TR-SWAP-BAD", cfg)
    _people(room)
    room.set_layout([TableLayout("T3", ("T3-S1", "T3-S2"))])
    room.create_roster(week="W49-SWAP", class_id="W49-SWAP-C",
                       assignments=[SeatAssignment("STU-SWAP", "T3", "T3-S1")],
                       version="R1", at="08:20", reason="单换已寄更正后的泄漏反例", actor_id="EDIT-01")
    current_id = "SWAP-BAD-CUR-N1"
    swapped_correction = "SWAP-BAD-CORR-F1"
    room.register_card(make_card(card_id=current_id, week="W49-SWAP", deck_id="DECK-SWAP-v1", version="v1",
                                 constraint=north_exact_one(), source_type=SOURCE_PUBLISHED,
                                 source_ref="RPT-SWAP-N", assigned_table="T3", assigned_seat="T3-S1"))
    room.register_card(make_card(card_id=swapped_correction, week="W49-SWAP", deck_id="DECK-SWAP-CORR-v2", version="v2",
                                 constraint=floor_exact_one(), source_type=SOURCE_CORRECTION,
                                 source_ref="CORR-SWAPPED-EXACT-F1", assigned_table="T3", assigned_seat="T3-S1"))
    blocked_error = ""
    report_dict: Dict[str, Any] = {}
    tray_id = "TRAY-SWAP-BAD"
    try:
        room.prepare_tray(
            week="W49-SWAP", class_id="W49-SWAP-C", table_id="T3", seat_id="T3-S1", student_id="STU-SWAP",
            material_ids=[current_id, swapped_correction], editor_id="EDIT-01", at="09:47", tray_id=tray_id,
        )
    except TraySafetyError as exc:
        blocked_error = str(exc)
        report_dict = exc.report.to_dict()

    data = {
        "original_correction_tray_safe": safe_tray.safety.safe,
        "original_report": safe_tray.safety.to_dict(),
        "swapped_material": {
            "current_card": current_id,
            "swapped_correction_card": swapped_correction,
            "current_constraint": north_exact_one().to_dict(),
            "swapped_constraint": floor_exact_one().to_dict(),
        },
        "blocked_error": blocked_error,
        "blocked_report": report_dict,
        "issuances_after_block": len(room.issuances),
        "blocked_tray_records": len(room.blocked_trays),
        "composition": "{甲,乙}=1 与 {甲,乙,丙}=1 相减 => 丙=0；丙只剩一种回条",
    }
    lines = [
        "【合规换更正反例｜单换一份已寄更正即触发拦截】",
        f"原更正为整层[0,2]时，T3-S1卡盘安全={safe_tray.safety.safe}；"
        f"每个受保护家庭可能值={ {h: list(v) for h, v in safe_tray.safety.possible.items()} }。",
        "把该份更正换成整层 exact=1 后，本座可见材料为 北翼exact=1 + 整层exact=1。",
        f"系统拒绝签盘：{blocked_error}",
        f"强制答案={report_dict.get('forced')}；相关发放未发生，issuances={len(room.issuances)}。",
        "处置：不得发放该座位卡盘；应换回合规更正、隔离问题卡或调整可见组合后重新审签。",
    ]
    return Section(key="correction_swap", title="更正换版：联合约束只剩一种答案", lines=lines, data=data, room=room)


def _roster_move_section() -> Section:
    room = TrainingRoom("TR-MOVE", week_config(WEEK))
    _people(room)
    room.set_layout([TableLayout("T1", ("T1-S1",)), TableLayout("T2", ("T2-S1",))])
    class_id = "W49-MOVE-C2"
    room.register_review(
        review_id="REV-MOVE-OLD-APPROVAL", week=WEEK, class_id=class_id, roster_version="R1",
        card_version="v2", approved_at="08:30", reviewer_id="EDIT-01",
        note="原审版只批准 STU-07 在 T1-S1；未覆盖 T2 遗留卡可见性",
    )
    room.create_roster(
        week=WEEK, class_id=class_id,
        assignments=[SeatAssignment("STU-07", "T1", "T1-S1")],
        version="R1", at="08:20", reason="原课程清单：STU-07在T1", actor_id="EDIT-01",
    )
    t1_card = "MOVE-T1-C2-N1"
    t2_card = "MOVE-T2-C2-N1"
    old_card = "OLD-W49-C1-T2-09"
    room.register_card(make_card(card_id=t1_card, week=WEEK, deck_id="DECK-MOVE-C2-v2", version="v2",
                                 constraint=north_exact_one(), source_type=SOURCE_PUBLISHED,
                                 source_ref="RPT-MOVE-T1-N", assigned_table="T1", assigned_seat="T1-S1"))
    room.register_card(make_card(card_id=t2_card, week=WEEK, deck_id="DECK-MOVE-C2-v2", version="v2",
                                 constraint=north_exact_one(), source_type=SOURCE_PUBLISHED,
                                 source_ref="RPT-MOVE-T2-N", assigned_table="T2", assigned_seat="T2-S1"))
    room.register_card(make_card(card_id=old_card, week=WEEK, deck_id="DECK-W49-C1-v1", version="v1",
                                 constraint=floor_exact_one(), source_type=SOURCE_LEGACY,
                                 source_ref="RPT-W49-C1-T2-09", assigned_table="T2"))
    room.add_deck(deck_id="DECK-MOVE-C2-v2", week=WEEK, class_id=class_id, version="v2",
                  card_ids=[t1_card, t2_card])

    old_tray = room.prepare_tray(
        week=WEEK, class_id=class_id, table_id="T1", seat_id="T1-S1", student_id="STU-07",
        material_ids=[t1_card], editor_id="EDIT-01", at="08:35", roster_version="R1",
        review_id="REV-MOVE-OLD-APPROVAL", tray_id="TRAY-MOVE-T1-OLD",
    )
    moved_roster = room.supplement_roster(
        week=WEEK, class_id=class_id,
        changes=[SeatAssignment("STU-07", "T2", "T2-S1")],
        version="R2-RESTORED-MOVE", at="09:05",
        reason="还原课程清单，只把STU-07调到能看到前班遗留卡 OLD-W49-C1-T2-09 的T2",
        actor_id="EDIT-01",
    )
    blocked_error = ""
    blocked_report: Dict[str, Any] = {}
    try:
        room.prepare_tray(
            week=WEEK, class_id=class_id, table_id="T2", seat_id="T2-S1", student_id="STU-07",
            material_ids=[t2_card, old_card], editor_id="EDIT-01", at="09:08",
            roster_version="R2-RESTORED-MOVE", review_id="REV-MOVE-OLD-APPROVAL",
            tray_id="TRAY-MOVE-T2-BLOCKED",
        )
    except TraySafetyError as exc:
        blocked_error = str(exc)
        blocked_report = exc.report.to_dict()

    room.quarantine_card(old_card, actor_id="ROOM-01", at="09:12",
                         reason="遗留卡撤出可见桌面并隔离；之后重新审签")
    remediated = room.prepare_tray(
        week=WEEK, class_id=class_id, table_id="T2", seat_id="T2-S1", student_id="STU-07",
        material_ids=[t2_card, old_card], editor_id="EDIT-01", at="09:14",
        roster_version="R2-RESTORED-MOVE", review_id="REV-MOVE-OLD-APPROVAL",
        tray_id="TRAY-MOVE-T2-REMEDIATED",
    )

    data = {
        "old_review_id": "REV-MOVE-OLD-APPROVAL",
        "old_t1_tray_safe": old_tray.safety.safe,
        "moved_roster_version": moved_roster.version,
        "move_only_student": "STU-07",
        "visible_after_move": [t2_card, old_card],
        "blocked_error": blocked_error,
        "blocked_report": blocked_report,
        "stale_review_did_not_authorize": len(room.issuances) == 0,
        "remediation": {
            "quarantined_card": old_card,
            "new_tray_id": remediated.tray_id,
            "safe": remediated.safety.safe,
            "visible_materials_after_quarantine": list(remediated.material_ids),
        },
    }
    lines = [
        "【调座反例｜旧审版不能保证换桌后照旧开课】",
        f"原 R1 清单中 STU-07 在 T1，T1卡盘安全={old_tray.safety.safe}，旧审版 "
        "REV-MOVE-OLD-APPROVAL 曾通过。",
        "还原清单并只把 STU-07 调到 T2；T2 同时有本班 N=1 卡和前班遗留整层 exact=1 卡。",
        f"新座位复核被挡：{blocked_error}",
        f"强制答案={blocked_report.get('forced')}；即使携带旧 review_id 也未签发/发放。",
        f"补救：隔离遗留卡 {old_card} 后，新卡盘 {remediated.tray_id} safe={remediated.safety.safe}，"
        f"实际可见材料={list(remediated.material_ids)}。",
    ]
    return Section(key="roster_move", title="还原清单并调座：旧审版失效", lines=lines, data=data, room=room)


def _normal_class_section() -> Section:
    cfg = week_config("W50")
    room = TrainingRoom("TR-NORMAL", cfg)
    _people(room)
    room.set_layout([
        TableLayout("T1", ("T1-S1", "T1-S2")),
        TableLayout("T2", ("T2-S1", "T2-S2")),
    ])
    class_id = "W50-C01"
    deck_id = "DECK-W50-C01-v1"
    assignments = [
        SeatAssignment(f"NORM-{i:02d}", f"T{(i-1)//2+1}", f"T{(i-1)//2+1}-S{(i-1)%2+1}")
        for i in range(1, 5)
    ]
    room.create_roster(week="W50", class_id=class_id, assignments=assignments, version="R1",
                       at="08:20", reason="换新周W50、班号W50-C01、新卡片v1的普通课", actor_id="EDIT-01")
    room.schedule_class(week="W50", class_id=class_id, planned_slot=3, at="09:48", actor_id="ROOM-01")

    specs = [
        ("T1", "T1-S1", "NORM-01", [("N50-T1-S1-A", north_exact_one(), SOURCE_PUBLISHED, "RPT-W50-N-01"),
                                     ("N50-T1-S1-B", floor_range_0_2_correction(), SOURCE_CORRECTION, "CORR-W50-01")]),
        ("T1", "T1-S2", "NORM-02", [("N50-T1-S2-A", floor_exact_one(), SOURCE_PUBLISHED, "RPT-W50-F-01"),
                                     ("N50-T1-S2-B", north_range_0_1_borrowed(), SOURCE_BORROWED, "BORROW-W50-N-01")]),
        ("T2", "T2-S1", "NORM-03", [("N50-T2-S1-A", floor_exact_one(), SOURCE_PUBLISHED, "RPT-W50-F-02"),
                                     ("N50-T2-S1-B", floor_range_1_2(), SOURCE_PUBLISHED, "RPT-W50-F-R12")]),
        ("T2", "T2-S2", "NORM-04", [("N50-T2-S2-A", north_exact_one(), SOURCE_PUBLISHED, "RPT-W50-N-02"),
                                     ("N50-T2-S2-B", north_blank_range(), SOURCE_PUBLISHED, "RPT-W50-N-BLANK")]),
    ]
    all_cards: List[str] = []
    trays: List[CardTray] = []
    for table, seat, student, cards in specs:
        ids = []
        for card_id, constraint, source_type, source_ref in cards:
            room.register_card(make_card(
                card_id=card_id, week="W50", deck_id=deck_id, version="v1", constraint=constraint,
                source_type=source_type, source_ref=source_ref, assigned_table=table, assigned_seat=seat,
            ))
            ids.append(card_id)
            all_cards.append(card_id)
        tray = room.prepare_tray(week="W50", class_id=class_id, table_id=table, seat_id=seat,
                                 student_id=student, material_ids=ids, editor_id="EDIT-01", at="09:46",
                                 tray_id=f"TRAY-W50-{table}-{seat}")
        trays.append(tray)
    room.add_deck(deck_id=deck_id, week="W50", class_id=class_id, version="v1", card_ids=all_cards)

    issuances = [
        room.issue_seat_cards(
            week="W50", class_id=class_id, table_id=t.table_id, seat_id=t.seat_id,
            actor_id="TEACH-01", at="10:00", tray_id=t.tray_id, slot=3,
        )
        for t in trays
    ]
    slips = []
    for i, tray in enumerate(trays, 1):
        slips.append(room.record_answer_slip(
            week="W50", class_id=class_id, table_id=tray.table_id, seat_id=tray.seat_id,
            card_ids=tray.material_ids, responses={cid: i % 2 for cid in tray.material_ids},
            submitted_at="10:28",
        ))
    for table in ("T1", "T2"):
        ids = [cid for cid in all_cards if cid.startswith(f"N50-{table}-")]
        room.record_card_returns(week="W50", class_id=class_id, table_id=table, card_ids=ids,
                                 actor_id="TA-01", at="10:34", location=f"CAB-01/CELL-{table}")
    reconciliation = room.reconcile_class(class_id)
    trace = room.trace_card("N50-T2-S1-A")
    snapshot = room.to_json()
    import json
    snapshot_ok = bool(json.loads(snapshot)["event_log"])

    data = {
        "week": "W50",
        "class_id": class_id,
        "card_version": "v1",
        "cabinet_initially_empty_of_locks": not room.cabinet.locked,
        "trays": [t.to_dict() for t in trays],
        "issuances": [i.to_dict() for i in issuances],
        "answer_slips": [s.to_dict() for s in slips],
        "reconciliation": reconciliation,
        "trace_example": {
            "card": trace["card"],
            "issuance_id": trace["issuances"][0]["issuance_id"],
            "answer_slip_id": trace["answer_slips"][0]["slip_id"],
            "return_id": trace["returns"][0]["return_id"],
        },
        "json_snapshot_events": len(json.loads(snapshot)["event_log"]),
        "json_snapshot_roundtrip_parseable": snapshot_ok,
    }
    lines = [
        "【普通课端到端｜新材料合规 + 教师权限 + 无柜锁】",
        "换新周 W50、班号 W50-C01、卡片 v1；4个座位卡盘全部通过两类回条检查。",
        f"发卡批次 {len(issuances)}（10:00）-> 匿名回条 {len(slips)}（10:28）-> 返柜 {reconciliation['returned_count']}/"
        f"{reconciliation['unique_issued_count']}张（10:34），complete={reconciliation['complete']}。",
        f"实际来件追溯 N50-T2-S1-A：issuance={data['trace_example']['issuance_id']}，"
        f"answer={data['trace_example']['answer_slip_id']}，return={data['trace_example']['return_id']}。",
        f"JSON审计快照可解析，事件数={data['json_snapshot_events']}。",
    ]
    return Section(key="normal_class", title="普通课：发卡→真实交卷→返柜全闭环", lines=lines, data=data, room=room)


def run_training_brief() -> TrainingBrief:
    main = _main_section()
    sealed = _sealed_section()
    missed = _missed_deadline_section()
    swap = _correction_swap_section()
    move = _roster_move_section()
    normal = _normal_class_section()

    answer = (
        "不能仅凭‘同一教室曾验收通过’照旧开课。主案中，前班漏卡虽在第3格开始时仍有告警，"
        "但值班人在10:00发卡截止前从返柜堆找到 K-W49-C1-T2-03，并同时核对卡号与原桌T2；"
        "周老师第3格逐桌确认全部有效，且8个座位的实际可见材料联合约束均仍让甲、乙、丙保留0/1两类回条。"
        "因此只启用 shared_counter 服务，第二班可在第3格10:00真领卡、10:28交匿名回条、10:34全部返柜。"
        "封存柜对照会占用唯一柜连续第3-4格，最早第5格；漏确认、更正换版或调座看到遗留卡时则必须挂起/挡发/改课。"
    )
    opening = [
        "=" * 78,
        "训练室题卡交接演练：前班留卡后，下一班能否照原计划开课？",
        "=" * 78,
        answer,
        "",
    ]
    lines = opening + main.lines + [""] + sealed.lines + [""] + missed.lines + [""] + swap.lines + [""] + move.lines + [""] + normal.lines

    data = {
        "answer": answer,
        "selected_service": SERVICE_SHARED,
        "main": main.data,
        "sealed_alternative": sealed.data,
        "missed_deadline_case": missed.data,
        "correction_swap_case": swap.data,
        "roster_move_case": move.data,
        "normal_class_case": normal.data,
    }
    return TrainingBrief(
        answer=answer,
        selected_service=SERVICE_SHARED,
        lines=lines,
        data=data,
        main_room=main.room,
        sealed_room=sealed.room,
        missed_room=missed.room,
        swap_room=swap.room,
        move_room=move.room,
        normal_room=normal.room,
    )
