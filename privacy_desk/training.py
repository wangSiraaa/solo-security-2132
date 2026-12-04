"""Training-room card handover desk.

This module is the physical-classroom counterpart of the privacy publishing
desk.  A "card" is a printed exercise card made from an already public
synthetic report, a mailed correction, or material lawfully borrowed earlier
in the week.  Before a card tray may be co-held at a seat, the desk collects
*every* constraint legally visible at that seat and runs the same binary
privacy engine as :mod:`privacy_desk.privacy`.

The physical rules are modelled explicitly:

* a room has registered people with independent authority roles;
* it has a real cabinet with cells and a fixed seat/table layout;
* the unique cabinet can be occupied by a two-slot sealed inventory;
* ``shared_counter`` handover requires an effective, signed confirmation for
  every table (what was really returned and what may be issued);
* ``sealed_cabinet`` handover uses a whole-set inventory, seal and receipt and
  does not require desk-by-desk signing;
* issuance, anonymous answer slips and card returns are append-only records;
* a later registration may create a new roster version but can never rewrite
  the seat/version snapshot already captured by an issuance.

The safety calculus never reads student answers or private household truth;
it reasons only over the constraints carried by visible materials.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .model import Constraint, PrivacyError, WeekConfig
from .privacy import forced_answers, is_safe, possible_values

# -- authority and service constants --------------------------------------

ROLE_EDITOR = "course_editor"
ROLE_DUTY = "duty_officer"
ROLE_TEACHER = "desk_teacher"
ROLE_TA = "teaching_assistant"
ROLE_MANAGER = "room_manager"

SERVICE_SHARED = "shared_counter"
SERVICE_SEALED = "sealed_cabinet"

SOURCE_PUBLISHED = "published_report"
SOURCE_MAILED = "mailed_report"
SOURCE_CORRECTION = "correction"
SOURCE_BORROWED = "borrowed_material"
SOURCE_LEGACY = "legacy_card"


class TrainingDeskError(Exception):
    """Base class for training-room protocol violations."""


class AuthorityError(TrainingDeskError):
    """A person lacks the role or time window required for an action."""


class HandoverNotReady(TrainingDeskError):
    """A table/cabinet is not in a state that permits issuance."""


class RecoveryMatchError(TrainingDeskError):
    """A found return-pile card does not match the alert manifest."""


class ImmutableRecordError(TrainingDeskError):
    """A caller tried to rewrite material already issued to a seat."""


class TraySafetyError(TrainingDeskError):
    """A proposed seat tray would leave a protected answer uniquely forced."""

    def __init__(self, tray_id: str, report: "TraySafetyReport") -> None:
        self.tray_id = tray_id
        self.report = report
        forced = ", ".join(f"{h}={v}" for h, v in sorted(report.forced.items()))
        super().__init__(
            f"tray {tray_id!r} is not safe for co-holding; forced answers: {forced or 'inconsistent constraints'}"
        )


# -- small deterministic signing helpers -----------------------------------

def canonical_payload(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sign_payload(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_payload(payload).encode("utf-8")).hexdigest()[:16]


def minute_of_day(value: str) -> int:
    """Parse ``HH:MM`` or an ISO timestamp's time component."""
    text = value
    if "T" in text:
        text = text.split("T", 1)[1]
    if len(text) >= 5 and text[2] == ":":
        return int(text[:2]) * 60 + int(text[3:5])
    if ":" in text:
        hour, minute = text.split(":", 1)[:2]
        return int(hour) * 60 + int(minute)
    return 0


# -- layout / people / physical objects ------------------------------------

@dataclass(frozen=True)
class Person:
    person_id: str
    name: str
    roles: Tuple[str, ...]

    def has_role(self, role: str) -> bool:
        return role in self.roles


@dataclass(frozen=True)
class GridSlot:
    index: int
    label: str
    start: str
    end: str
    desk_teacher_available: bool = False
    note: str = ""


DEFAULT_SLOTS: Tuple[GridSlot, ...] = (
    GridSlot(1, "第1格", "08:00", "08:45", False, "第一班常规时段"),
    GridSlot(2, "第2格", "08:55", "09:40", False, "第一班在第3格前完成"),
    GridSlot(3, "第3格", "09:50", "10:35", True, "逐桌签发教师仅本格可用；发卡截止10:00"),
    GridSlot(4, "第4格", "10:45", "11:30", False, "教师已售另一场监考"),
    GridSlot(5, "第5格", "11:40", "12:25", False, "场地不足时允许的补课格"),
)


@dataclass(frozen=True)
class TableLayout:
    table_id: str
    seat_ids: Tuple[str, ...]


@dataclass(frozen=True)
class SeatLayout:
    room_id: str
    tables: Tuple[TableLayout, ...]

    def table(self, table_id: str) -> TableLayout:
        for table in self.tables:
            if table.table_id == table_id:
                return table
        raise TrainingDeskError(f"unknown table {table_id!r}")

    def has_seat(self, table_id: str, seat_id: str) -> bool:
        try:
            return seat_id in self.table(table_id).seat_ids
        except TrainingDeskError:
            return False


@dataclass
class Cabinet:
    cabinet_id: str
    cell_ids: Tuple[str, ...]
    locked: bool = False
    lock_service: Optional[str] = None
    lock_class_id: Optional[str] = None
    lock_start_slot: Optional[int] = None
    lock_end_slot: Optional[int] = None
    seal_id: Optional[str] = None
    seal_hash: Optional[str] = None

    def acquire_counting_lock(
        self,
        *,
        service: str,
        class_id: str,
        start_slot: int,
        end_slot: int,
    ) -> None:
        if self.locked:
            raise HandoverNotReady(
                f"cabinet {self.cabinet_id} is already locked by {self.lock_service}/{self.lock_class_id}"
            )
        self.locked = True
        self.lock_service = service
        self.lock_class_id = class_id
        self.lock_start_slot = start_slot
        self.lock_end_slot = end_slot

    def seal(self, seal_id: str, seal_hash: str) -> None:
        self.seal_id = seal_id
        self.seal_hash = seal_hash

    def release(self) -> None:
        self.locked = False
        self.lock_service = None
        self.lock_class_id = None
        self.lock_start_slot = None
        self.lock_end_slot = None


@dataclass(frozen=True)
class Card:
    """An immutable physical exercise card and the public constraint it carries."""

    card_id: str
    week: str
    deck_id: str
    version: str
    constraint: Constraint
    source_type: str = SOURCE_PUBLISHED
    source_ref: str = ""
    assigned_table: Optional[str] = None
    assigned_seat: Optional[str] = None
    signature: str = ""

    def signed(self) -> "Card":
        payload = {
            "card_id": self.card_id,
            "week": self.week,
            "deck_id": self.deck_id,
            "version": self.version,
            "constraint": self.constraint.to_dict(),
            "source_type": self.source_type,
            "source_ref": self.source_ref,
            "assigned_table": self.assigned_table,
            "assigned_seat": self.assigned_seat,
        }
        return replace(self, signature=sign_payload(payload))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "card_id": self.card_id,
            "week": self.week,
            "deck_id": self.deck_id,
            "version": self.version,
            "constraint": self.constraint.to_dict(),
            "source_type": self.source_type,
            "source_ref": self.source_ref,
            "assigned_table": self.assigned_table,
            "assigned_seat": self.assigned_seat,
            "signature": self.signature,
        }


def make_card(**kwargs: Any) -> Card:
    return Card(**kwargs).signed()


@dataclass
class CardDeck:
    deck_id: str
    week: str
    class_id: str
    version: str
    card_ids: List[str]
    manifest_signature: str = ""

    def sign_manifest(self) -> str:
        self.manifest_signature = sign_payload(
            {
                "deck_id": self.deck_id,
                "week": self.week,
                "class_id": self.class_id,
                "version": self.version,
                "card_ids": list(self.card_ids),
            }
        )
        return self.manifest_signature

    def to_dict(self) -> Dict[str, Any]:
        return {
            "deck_id": self.deck_id,
            "week": self.week,
            "class_id": self.class_id,
            "version": self.version,
            "card_ids": list(self.card_ids),
            "manifest_signature": self.manifest_signature,
        }


@dataclass(frozen=True)
class SeatAssignment:
    student_id: str
    table_id: str
    seat_id: str


@dataclass(frozen=True)
class RosterVersion:
    roster_id: str
    week: str
    class_id: str
    version: str
    assignments: Tuple[SeatAssignment, ...]
    created_at: str
    reason: str

    def assignment_for_seat(self, table_id: str, seat_id: str) -> Optional[SeatAssignment]:
        for item in self.assignments:
            if item.table_id == table_id and item.seat_id == seat_id:
                return item
        return None

    def assignment_for_student(self, student_id: str) -> Optional[SeatAssignment]:
        for item in self.assignments:
            if item.student_id == student_id:
                return item
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "roster_id": self.roster_id,
            "week": self.week,
            "class_id": self.class_id,
            "version": self.version,
            "assignments": [vars(a) for a in self.assignments],
            "created_at": self.created_at,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class TraySafetyReport:
    safe: bool
    forced: Dict[str, int]
    possible: Dict[str, Tuple[int, ...]]
    material_ids: Tuple[str, ...]
    excluded_quarantined: Tuple[str, ...] = ()
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "safe": self.safe,
            "forced": dict(self.forced),
            "possible": {h: list(v) for h, v in self.possible.items()},
            "material_ids": list(self.material_ids),
            "excluded_quarantined": list(self.excluded_quarantined),
            "reason": self.reason,
            "two_answer_types_for_every_protected": self.safe,
        }


@dataclass(frozen=True)
class CardTray:
    tray_id: str
    week: str
    class_id: str
    table_id: str
    seat_id: str
    roster_version: str
    student_id: Optional[str]
    material_ids: Tuple[str, ...]
    editor_id: str
    review_id: Optional[str]
    created_at: str
    safety: TraySafetyReport
    signature: str

    @property
    def card_ids(self) -> Tuple[str, ...]:
        return self.material_ids

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tray_id": self.tray_id,
            "week": self.week,
            "class_id": self.class_id,
            "table_id": self.table_id,
            "seat_id": self.seat_id,
            "roster_version": self.roster_version,
            "student_id": self.student_id,
            "material_ids": list(self.material_ids),
            "editor_id": self.editor_id,
            "review_id": self.review_id,
            "created_at": self.created_at,
            "safety": self.safety.to_dict(),
            "signature": self.signature,
        }


@dataclass(frozen=True)
class RoomEvent:
    event_id: str
    seq: int
    at: str
    slot: Optional[int]
    kind: str
    actor_id: str
    week: str
    class_id: str
    table_id: Optional[str]
    seat_id: Optional[str]
    payload: Dict[str, Any]
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "seq": self.seq,
            "at": self.at,
            "slot": self.slot,
            "kind": self.kind,
            "actor_id": self.actor_id,
            "week": self.week,
            "class_id": self.class_id,
            "table_id": self.table_id,
            "seat_id": self.seat_id,
            "payload": self.payload,
            "signature": self.signature,
        }


# -- handover / classroom records -----------------------------------------

@dataclass
class HandoverState:
    next_class_id: str
    previous_class_id: Optional[str]
    service: str
    teacher_id: str
    previous_deck_id: Optional[str]
    next_deck_id: Optional[str]
    opened_at: str
    desk_sign_slot: int = 3
    issuance_deadline: str = "10:00"


@dataclass(frozen=True)
class HandoverPlan:
    next_class_id: str
    previous_class_id: Optional[str]
    service: str
    feasible: bool
    earliest_slot: Optional[int]
    cabinet_occupied_slots: Tuple[int, ...]
    required_roles: Tuple[str, ...]
    steps: Tuple[str, ...]
    blockers: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass
class MissingCardAlert:
    alert_id: str
    week: str
    class_id: str
    card_id: str
    table_id: str
    opened_at: str
    slot: int
    reason: str
    status: str = "open"  # open | matched | resolved

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class ReturnPileFinding:
    finding_id: str
    alert_id: str
    found_at: str
    location: str
    scanned_card_id: str
    scanned_table: str
    actor_id: str
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class RecoveryMatch:
    recovery_id: str
    finding_id: str
    alert_id: str
    card_id: str
    expected_table: str
    scanned_table: str
    found_at: str
    matched_at: str
    location: str
    actor_id: str
    card_number_match: bool
    table_match: bool
    before_deadline: bool
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class TableConfirmation:
    confirmation_id: str
    next_class_id: str
    previous_class_id: Optional[str]
    table_id: str
    actor_id: str
    slot: int
    at: str
    returned_card_ids: Tuple[str, ...]
    issuable_card_ids: Tuple[str, ...]
    tray_ids: Tuple[str, ...]
    recovery_ids: Tuple[str, ...]
    effective: bool
    reason: str
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class IssuanceRecord:
    issuance_id: str
    week: str
    class_id: str
    table_id: str
    seat_id: str
    student_id: Optional[str]
    roster_version: str
    card_version: str
    card_ids: Tuple[str, ...]
    tray_id: str
    confirmation_id: Optional[str]
    actor_id: str
    issued_at: str
    slot: Optional[int]
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class AnswerSlip:
    slip_id: str
    week: str
    class_id: str
    table_id: str
    seat_id: str
    seat_token: str
    card_ids: Tuple[str, ...]
    responses: Dict[str, Any]
    submitted_at: str
    actor_id: str
    signature: str
    anonymous: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class CardReturnRecord:
    return_id: str
    week: str
    class_id: str
    table_id: str
    card_ids: Tuple[str, ...]
    actor_id: str
    returned_at: str
    location: str
    condition: str
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass
class HoldRecord:
    hold_id: str
    week: str
    class_id: str
    table_id: Optional[str]
    kind: str
    reason: str
    opened_at: str
    slot: Optional[int]
    actor_id: str
    status: str = "open"
    resolved_at: Optional[str] = None
    resolution: str = ""
    evidence_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class ScheduleRecord:
    class_id: str
    week: str
    planned_slot: int
    planned_at: str
    actor_id: str
    status: str = "planned"

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class ScheduleChange:
    change_id: str
    class_id: str
    from_slot: int
    to_slot: int
    reason: str
    actor_id: str
    at: str
    authorization: str
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class InventoryCount:
    inventory_id: str
    previous_class_id: str
    cabinet_id: str
    start_slot: int
    end_slot: int
    counted_card_ids: Tuple[str, ...]
    missing_card_ids: Tuple[str, ...]
    counted_at: str
    actor_id: str
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class SealedHandover:
    seal_id: str
    inventory_id: str
    cabinet_id: str
    seal_hash: str
    sealed_at: str
    slot: int
    sealer_id: str
    receiver_id: str
    received_at: Optional[str]
    received: bool
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


@dataclass(frozen=True)
class BlockedChange:
    blocked_id: str
    target_issuance_id: str
    requested: Dict[str, Any]
    actor_id: str
    at: str
    reason: str
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return vars(self)


# -- the room / desk facade -------------------------------------------------

class TrainingRoom:
    """Stateful, auditable training-room handover desk."""

    def __init__(
        self,
        room_id: str = "TR-01",
        config: Optional[WeekConfig] = None,
        calendar: Sequence[GridSlot] = DEFAULT_SLOTS,
    ) -> None:
        self.room_id = room_id
        self.config = config or WeekConfig(
            week_id="W49",
            households=("甲", "乙", "丙"),
            groups={"北翼": ("甲", "乙"), "整层": ("甲", "乙", "丙")},
            protected=("甲", "乙", "丙"),
        )
        self.calendar: Dict[int, GridSlot] = {s.index: s for s in calendar}
        self.persons: Dict[str, Person] = {}
        self.layout: Optional[SeatLayout] = None
        self.cabinet = Cabinet("CAB-01", ("CELL-A", "CELL-B", "CELL-C", "CELL-D", "RETURN-PILE", "SEALED"))

        self.cards: Dict[str, Card] = {}
        self.decks: Dict[str, CardDeck] = {}
        self.rosters: Dict[str, List[RosterVersion]] = {}
        self.reviews: Dict[str, Dict[str, Any]] = {}

        self.events: List[RoomEvent] = []
        self._event_seq = 0
        self._counter = 0

        self.handovers: Dict[str, HandoverState] = {}
        self.schedules: Dict[str, ScheduleRecord] = {}
        self.alerts: Dict[str, MissingCardAlert] = {}
        self.findings: Dict[str, ReturnPileFinding] = {}
        self.recoveries: Dict[str, RecoveryMatch] = {}
        self.holds: List[HoldRecord] = []
        self.schedule_changes: List[ScheduleChange] = []
        self.trays: Dict[str, CardTray] = {}
        self.confirmations: Dict[str, List[TableConfirmation]] = {}
        self.issuances: List[IssuanceRecord] = []
        self.answer_slips: List[AnswerSlip] = []
        self.returns: List[CardReturnRecord] = []
        self.inventories: Dict[str, InventoryCount] = {}
        self.seals: Dict[str, SealedHandover] = {}
        self.blocked_changes: List[BlockedChange] = []
        self.blocked_trays: List[Dict[str, Any]] = []
        self.quarantined: set[str] = set()
        self._issued_card_ids: set[str] = set()
        self._returned_card_ids: set[str] = set()

    # -- identifiers / events / signatures ----------------------------------
    def _new_id(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}-{self._counter:04d}"

    def _emit(
        self,
        kind: str,
        *,
        actor_id: str = "system",
        at: str = "",
        slot: Optional[int] = None,
        week: str = "",
        class_id: str = "",
        table_id: Optional[str] = None,
        seat_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> RoomEvent:
        self._event_seq += 1
        event_id = f"EVT-{self._event_seq:04d}"
        body = payload or {}
        signature = sign_payload(
            {
                "event_id": event_id,
                "seq": self._event_seq,
                "at": at,
                "slot": slot,
                "kind": kind,
                "actor_id": actor_id,
                "week": week,
                "class_id": class_id,
                "table_id": table_id,
                "seat_id": seat_id,
                "payload": body,
            }
        )
        event = RoomEvent(
            event_id=event_id,
            seq=self._event_seq,
            at=at,
            slot=slot,
            kind=kind,
            actor_id=actor_id,
            week=week,
            class_id=class_id,
            table_id=table_id,
            seat_id=seat_id,
            payload=dict(body),
            signature=signature,
        )
        self.events.append(event)
        return event

    def _signed_record(self, prefix: str, payload: Dict[str, Any]) -> Tuple[str, str]:
        record_id = self._new_id(prefix)
        signed_payload = dict(payload)
        signed_payload["record_id"] = record_id
        return record_id, sign_payload(signed_payload)

    # -- registration -------------------------------------------------------
    def register_person(self, person: Person) -> Person:
        self.persons[person.person_id] = person
        return person

    def require_person(self, person_id: str, role: Optional[str] = None) -> Person:
        person = self.persons.get(person_id)
        if person is None:
            raise AuthorityError(f"unregistered person {person_id!r}")
        if role is not None and not person.has_role(role):
            raise AuthorityError(
                f"person {person_id!r} ({person.name}) lacks role {role!r}; roles={person.roles}"
            )
        return person

    def set_layout(self, tables: Sequence[TableLayout]) -> SeatLayout:
        if not tables:
            raise TrainingDeskError("a room layout requires at least one table")
        seen: set[str] = set()
        for table in tables:
            if not table.seat_ids:
                raise TrainingDeskError(f"table {table.table_id!r} has no seats")
            for seat in table.seat_ids:
                if seat in seen:
                    raise TrainingDeskError(f"duplicate seat {seat!r} in layout")
                seen.add(seat)
        self.layout = SeatLayout(self.room_id, tuple(tables))
        self._emit("layout.set", payload={"room_id": self.room_id, "tables": [vars(t) for t in tables]})
        return self.layout

    def register_card(self, card: Card) -> Card:
        if card.card_id in self.cards:
            raise TrainingDeskError(f"duplicate card id {card.card_id!r}")
        stored = card if card.signature else card.signed()
        self.cards[stored.card_id] = stored
        self._emit(
            "card.registered",
            actor_id="material-registry",
            week=stored.week,
            class_id=stored.deck_id,
            table_id=stored.assigned_table,
            seat_id=stored.assigned_seat,
            payload={"card": stored.to_dict()},
        )
        return stored

    def add_deck(
        self,
        *,
        deck_id: str,
        week: str,
        class_id: str,
        version: str,
        card_ids: Sequence[str],
    ) -> CardDeck:
        ids = tuple(card_ids)
        for card_id in ids:
            if card_id not in self.cards:
                raise TrainingDeskError(f"deck {deck_id!r} references unknown card {card_id!r}")
        deck = CardDeck(deck_id, week, class_id, version, list(ids))
        deck.sign_manifest()
        self.decks[deck_id] = deck
        self._emit("deck.registered", week=week, class_id=class_id, payload=deck.to_dict())
        return deck

    def register_review(
        self,
        *,
        review_id: str,
        week: str,
        class_id: str,
        roster_version: str,
        card_version: str,
        approved_at: str,
        reviewer_id: str,
        note: str = "",
    ) -> Dict[str, Any]:
        record = {
            "review_id": review_id,
            "week": week,
            "class_id": class_id,
            "roster_version": roster_version,
            "card_version": card_version,
            "approved_at": approved_at,
            "reviewer_id": reviewer_id,
            "note": note,
            "valid_for_current_state": False,
        }
        self.reviews[review_id] = record
        self._emit("review.registered", actor_id=reviewer_id, at=approved_at, week=week, class_id=class_id, payload=record)
        return dict(record)

    def quarantine_card(self, card_id: str, *, actor_id: str, at: str, reason: str) -> None:
        self.require_person(actor_id, ROLE_MANAGER)
        if card_id not in self.cards:
            raise TrainingDeskError(f"unknown card {card_id!r}")
        self.quarantined.add(card_id)
        self._emit("card.quarantined", actor_id=actor_id, at=at, payload={"card_id": card_id, "reason": reason})

    # -- rosters: append-only versions -------------------------------------
    def _validate_assignments(self, assignments: Sequence[SeatAssignment]) -> None:
        if self.layout is None:
            raise TrainingDeskError("set a seat layout before creating a roster")
        occupied: Dict[Tuple[str, str], str] = {}
        students: set[str] = set()
        for item in assignments:
            if not self.layout.has_seat(item.table_id, item.seat_id):
                raise TrainingDeskError(
                    f"assignment {item.student_id!r} uses unknown seat {item.table_id}/{item.seat_id}"
                )
            seat_key = (item.table_id, item.seat_id)
            if seat_key in occupied and occupied[seat_key] != item.student_id:
                raise TrainingDeskError(f"seat {seat_key} assigned to multiple students")
            if item.student_id in students:
                raise TrainingDeskError(f"student {item.student_id!r} appears twice in one roster")
            occupied[seat_key] = item.student_id
            students.add(item.student_id)

    def create_roster(
        self,
        *,
        week: str,
        class_id: str,
        assignments: Sequence[SeatAssignment],
        version: str = "R1",
        at: str,
        reason: str,
        actor_id: str = ROLE_EDITOR,
    ) -> RosterVersion:
        self.require_person(actor_id, ROLE_EDITOR)
        self._validate_assignments(assignments)
        roster = RosterVersion(
            roster_id=f"ROSTER-{class_id}-{version}",
            week=week,
            class_id=class_id,
            version=version,
            assignments=tuple(assignments),
            created_at=at,
            reason=reason,
        )
        self.rosters.setdefault(class_id, []).append(roster)
        self._emit(
            "roster.created",
            actor_id=actor_id,
            at=at,
            week=week,
            class_id=class_id,
            payload=roster.to_dict(),
        )
        return roster

    def current_roster(self, class_id: str) -> RosterVersion:
        versions = self.rosters.get(class_id)
        if not versions:
            raise TrainingDeskError(f"no roster for class {class_id!r}")
        return versions[-1]

    def supplement_roster(
        self,
        *,
        week: str,
        class_id: str,
        changes: Sequence[SeatAssignment],
        version: str,
        at: str,
        reason: str,
        actor_id: str = ROLE_EDITOR,
    ) -> RosterVersion:
        """Append a new roster version.

        Existing :class:`IssuanceRecord` objects keep the ``roster_version``
        and seat snapshot they were issued with; this method never rewrites
        them.
        """
        self.require_person(actor_id, ROLE_EDITOR)
        current = self.current_roster(class_id)
        by_student = {a.student_id: a for a in current.assignments}
        for change in changes:
            by_student[change.student_id] = change
        assignments = tuple(by_student.values())
        self._validate_assignments(assignments)
        roster = RosterVersion(
            roster_id=f"ROSTER-{class_id}-{version}",
            week=week,
            class_id=class_id,
            version=version,
            assignments=assignments,
            created_at=at,
            reason=reason,
        )
        self.rosters[class_id].append(roster)
        self._emit(
            "roster.supplemented",
            actor_id=actor_id,
            at=at,
            week=week,
            class_id=class_id,
            payload=roster.to_dict(),
        )
        return roster

    def attempt_material_reassignment(
        self,
        issuance_id: str,
        *,
        new_table_id: str,
        new_seat_id: str,
        new_version: str,
        actor_id: str,
        at: str,
        reason: str,
    ) -> BlockedChange:
        """Reject a later attempt to move already-issued material to another seat/version."""
        issuance = next((i for i in self.issuances if i.issuance_id == issuance_id), None)
        if issuance is None:
            raise TrainingDeskError(f"unknown issuance {issuance_id!r}")
        payload = {
            "target_issuance_id": issuance_id,
            "requested": {
                "new_table_id": new_table_id,
                "new_seat_id": new_seat_id,
                "new_version": new_version,
                "original": {
                    "table_id": issuance.table_id,
                    "seat_id": issuance.seat_id,
                    "roster_version": issuance.roster_version,
                    "card_version": issuance.card_version,
                    "card_ids": list(issuance.card_ids),
                },
                "reason": reason,
            },
            "actor_id": actor_id,
            "at": at,
        }
        blocked_id, signature = self._signed_record("BLOCK", payload)
        record = BlockedChange(
            blocked_id=blocked_id,
            target_issuance_id=issuance_id,
            requested=payload["requested"],
            actor_id=actor_id,
            at=at,
            reason="already issued material is an immutable seat/version snapshot",
            signature=signature,
        )
        self.blocked_changes.append(record)
        self._emit("material.reassignment_blocked", actor_id=actor_id, at=at, class_id=issuance.class_id,
                   table_id=issuance.table_id, seat_id=issuance.seat_id, payload=record.to_dict())
        raise ImmutableRecordError(
            f"issuance {issuance_id!r} was already received at "
            f"{issuance.table_id}/{issuance.seat_id} under roster {issuance.roster_version} "
            f"and card version {issuance.card_version}; a later registration cannot change it to "
            f"{new_table_id}/{new_seat_id} version {new_version}"
        )

    # -- privacy evaluation -------------------------------------------------
    def check_materials(self, materials: Sequence[Card]) -> TraySafetyReport:
        visible = [c for c in materials if c.card_id not in self.quarantined]
        excluded = tuple(c.card_id for c in materials if c.card_id in self.quarantined)
        constraints = [c.constraint for c in visible]
        safe = is_safe(self.config, constraints)
        forced = forced_answers(self.config, constraints)
        possible = {
            h: tuple(sorted(possible_values(self.config, constraints, h)))
            for h in self.config.protected
        }
        if not safe:
            if not constraints:
                reason = "empty material set is unexpectedly unsafe"
            elif forced:
                shown = ", ".join(f"{h}={v}" for h, v in sorted(forced.items()))
                reason = f"visible constraints uniquely force protected answer(s): {shown}"
            else:
                reason = "visible constraints are contradictory or leave a protected household with fewer than two answers"
        else:
            reason = "every protected household retains both possible return answers"
        return TraySafetyReport(
            safe=safe,
            forced=forced,
            possible=possible,
            material_ids=tuple(c.card_id for c in visible),
            excluded_quarantined=excluded,
            reason=reason,
        )

    def _materials_for(self, material_ids: Sequence[str]) -> List[Card]:
        materials: List[Card] = []
        for material_id in material_ids:
            card = self.cards.get(material_id)
            if card is None:
                raise TrainingDeskError(f"unknown visible material/card {material_id!r}")
            materials.append(card)
        return materials

    def prepare_tray(
        self,
        *,
        week: str,
        class_id: str,
        table_id: str,
        seat_id: str,
        material_ids: Sequence[str],
        editor_id: str,
        at: str,
        student_id: Optional[str] = None,
        roster_version: Optional[str] = None,
        review_id: Optional[str] = None,
        tray_id: Optional[str] = None,
    ) -> CardTray:
        """Sign a co-holding tray only after the seat-visible union passes privacy."""
        self.require_person(editor_id, ROLE_EDITOR)
        if self.layout is None or not self.layout.has_seat(table_id, seat_id):
            raise TrainingDeskError(f"unknown seat {table_id}/{seat_id}")
        roster = self.current_roster(class_id)
        if roster_version is not None:
            versions = [r for r in self.rosters[class_id] if r.version == roster_version]
            if not versions:
                raise TrainingDeskError(f"unknown roster version {roster_version!r}")
            roster = versions[-1]
        assignment = roster.assignment_for_seat(table_id, seat_id)
        if assignment is None:
            raise TrainingDeskError(f"roster {roster.version} has no student at {table_id}/{seat_id}")
        if student_id is not None and assignment.student_id != student_id:
            raise TrainingDeskError(
                f"student {student_id!r} is not assigned to {table_id}/{seat_id}; "
                f"roster says {assignment.student_id!r}"
            )
        student_id = assignment.student_id

        materials = self._materials_for(material_ids)
        report = self.check_materials(materials)
        tid = tray_id or self._new_id("TRAY")
        tray_payload = {
            "tray_id": tid,
            "week": week,
            "class_id": class_id,
            "table_id": table_id,
            "seat_id": seat_id,
            "roster_version": roster.version,
            "student_id": student_id,
            "material_ids": list(report.material_ids),
            "editor_id": editor_id,
            "review_id": review_id,
            "created_at": at,
            "safety": report.to_dict(),
        }
        signature = sign_payload(tray_payload)
        if not report.safe:
            blocked = {"request": tray_payload, "report": report.to_dict()}
            self.blocked_trays.append(blocked)
            self._emit(
                "tray.blocked",
                actor_id=editor_id,
                at=at,
                week=week,
                class_id=class_id,
                table_id=table_id,
                seat_id=seat_id,
                payload={"tray_id": tid, "report": report.to_dict(), "review_id": review_id},
            )
            raise TraySafetyError(tid, report)

        tray = CardTray(
            tray_id=tid,
            week=week,
            class_id=class_id,
            table_id=table_id,
            seat_id=seat_id,
            roster_version=roster.version,
            student_id=student_id,
            material_ids=report.material_ids,
            editor_id=editor_id,
            review_id=review_id,
            created_at=at,
            safety=report,
            signature=signature,
        )
        self.trays[tid] = tray
        self._emit(
            "tray.signed",
            actor_id=editor_id,
            at=at,
            week=week,
            class_id=class_id,
            table_id=table_id,
            seat_id=seat_id,
            payload=tray.to_dict(),
        )
        return tray

    # -- schedule and handover service selection ----------------------------
    def schedule_class(
        self,
        *,
        week: str,
        class_id: str,
        planned_slot: int,
        at: str,
        actor_id: str = ROLE_MANAGER,
    ) -> ScheduleRecord:
        self.require_person(actor_id, ROLE_MANAGER)
        if planned_slot not in self.calendar:
            raise TrainingDeskError(f"unknown grid slot {planned_slot!r}; known={sorted(self.calendar)}")
        record = ScheduleRecord(class_id=class_id, week=week, planned_slot=planned_slot, planned_at=at, actor_id=actor_id)
        self.schedules[class_id] = record
        self._emit("class.scheduled", actor_id=actor_id, at=at, slot=planned_slot, week=week, class_id=class_id,
                   payload=record.to_dict())
        return record

    def reschedule_class(
        self,
        *,
        class_id: str,
        to_slot: int,
        reason: str,
        actor_id: str,
        at: str,
        authorization: str,
        from_slot: Optional[int] = None,
    ) -> ScheduleChange:
        self.require_person(actor_id, ROLE_TEACHER)
        if class_id not in self.schedules:
            raise TrainingDeskError(f"class {class_id!r} has no schedule")
        if to_slot not in self.calendar:
            raise TrainingDeskError(f"unknown target slot {to_slot!r}")
        old_slot = from_slot or self.schedules[class_id].planned_slot
        change_id, signature = self._signed_record(
            "MOVE",
            {
                "class_id": class_id,
                "from_slot": old_slot,
                "to_slot": to_slot,
                "reason": reason,
                "actor_id": actor_id,
                "at": at,
                "authorization": authorization,
            },
        )
        change = ScheduleChange(
            change_id=change_id,
            class_id=class_id,
            from_slot=old_slot,
            to_slot=to_slot,
            reason=reason,
            actor_id=actor_id,
            at=at,
            authorization=authorization,
            signature=signature,
        )
        self.schedule_changes.append(change)
        schedule = self.schedules[class_id]
        self.schedules[class_id] = replace(schedule, planned_slot=to_slot, status="rescheduled")
        self._emit("class.rescheduled", actor_id=actor_id, at=at, slot=to_slot, class_id=class_id,
                   payload=change.to_dict())
        return change

    def handover_plan(
        self,
        *,
        next_class_id: str,
        previous_class_id: Optional[str],
        service: str,
        teacher_id: str = "TEACH-01",
        ta_id: str = "TA-01",
        start_slot: int = 3,
    ) -> HandoverPlan:
        if service not in (SERVICE_SHARED, SERVICE_SEALED):
            raise TrainingDeskError(f"unknown handover service {service!r}")
        blockers: List[str] = []
        steps: List[str] = []
        occupied: Tuple[int, ...] = ()
        earliest: Optional[int] = None
        required: Tuple[str, ...]

        if service == SERVICE_SHARED:
            required = (ROLE_TEACHER,)
            teacher = self.persons.get(teacher_id)
            if teacher is None or not teacher.has_role(ROLE_TEACHER):
                blockers.append(f"{teacher_id!r} is not a registered desk teacher")
            slot = self.calendar.get(start_slot)
            if slot is None or not slot.desk_teacher_available:
                blockers.append(f"desk-by-desk teacher is not available in slot {start_slot}")
            if not blockers:
                earliest = start_slot
                steps = (
                    "第3格开始登记前班漏交告警",
                    "在10:00发卡截止前于返柜堆找到并核对卡号/原桌",
                    "当值教师逐桌确认真收回与可发放卡片并签名",
                    "各座位卡盘通过隐私检查后于第3格发卡",
                )
        else:
            required = (ROLE_MANAGER, ROLE_TA)
            ta = self.persons.get(ta_id)
            if ta is None or not ta.has_role(ROLE_TA):
                blockers.append(f"{ta_id!r} is not a registered teaching assistant")
            end_slot = start_slot + 1
            if start_slot not in self.calendar or end_slot not in self.calendar:
                blockers.append(f"full inventory needs two consecutive slots starting at {start_slot}")
            elif self.cabinet.locked:
                blockers.append("unique cabinet is already locked")
            else:
                occupied = (start_slot, end_slot)
                # Counting/sealing occupies slots 3-4; the makeup grid is slot 5.
                earliest = end_slot + 1 if end_slot + 1 in self.calendar else None
                if earliest is None:
                    blockers.append("no later class slot available after two-slot inventory")
                steps = (
                    "签署一班一柜交接承诺",
                    "唯一柜在连续两格被整套清点占用",
                    "清点全部卡、封存并生成封条哈希",
                    "普通助教可接封存班柜；无需逐桌核签",
                    "最早在清点结束后的补课格（第5格）开课",
                )
        return HandoverPlan(
            next_class_id=next_class_id,
            previous_class_id=previous_class_id,
            service=service,
            feasible=not blockers,
            earliest_slot=earliest,
            cabinet_occupied_slots=occupied,
            required_roles=required,
            steps=steps,
            blockers=tuple(blockers),
        )

    def open_handover(
        self,
        *,
        previous_class_id: Optional[str],
        next_class_id: str,
        service: str,
        actor_id: str,
        at: str,
        teacher_id: str,
        previous_deck_id: Optional[str] = None,
        next_deck_id: Optional[str] = None,
        start_slot: int = 3,
    ) -> HandoverState:
        if next_class_id in self.handovers:
            existing = self.handovers[next_class_id]
            if existing.service != service:
                raise TrainingDeskError(
                    f"class {next_class_id!r} already opened {existing.service!r}; only one course service is active"
                )
            return existing
        self.require_person(actor_id, ROLE_MANAGER)
        if service == SERVICE_SHARED:
            self.require_person(teacher_id, ROLE_TEACHER)
        elif service == SERVICE_SEALED:
            self.require_person(actor_id, ROLE_MANAGER)
        state = HandoverState(
            next_class_id=next_class_id,
            previous_class_id=previous_class_id,
            service=service,
            teacher_id=teacher_id,
            previous_deck_id=previous_deck_id,
            next_deck_id=next_deck_id,
            opened_at=at,
            desk_sign_slot=start_slot if service == SERVICE_SHARED else 3,
        )
        self.handovers[next_class_id] = state
        self._emit(
            "handover.opened",
            actor_id=actor_id,
            at=at,
            slot=start_slot,
            class_id=next_class_id,
            payload={
                "previous_class_id": previous_class_id,
                "service": service,
                "teacher_id": teacher_id,
                "previous_deck_id": previous_deck_id,
                "next_deck_id": next_deck_id,
            },
        )
        return state

    # -- missing card discovery / recovery ----------------------------------
    def open_missing_alert(
        self,
        *,
        week: str,
        class_id: str,
        card_id: str,
        table_id: str,
        at: str,
        slot: int,
        actor_id: str = ROLE_DUTY,
        reason: str = "前班材料清点少一张，触发漏交提示",
    ) -> Tuple[MissingCardAlert, HoldRecord]:
        self.require_person(actor_id, ROLE_DUTY)
        if card_id not in self.cards:
            raise TrainingDeskError(f"unknown missing card {card_id!r}")
        alert_id = self._new_id("ALERT")
        alert = MissingCardAlert(
            alert_id=alert_id,
            week=week,
            class_id=class_id,
            card_id=card_id,
            table_id=table_id,
            opened_at=at,
            slot=slot,
            reason=reason,
        )
        self.alerts[alert_id] = alert
        hold_id = self._new_id("HOLD")
        hold = HoldRecord(
            hold_id=hold_id,
            week=week,
            class_id=class_id,
            table_id=table_id,
            kind="missing_previous_card",
            reason=f"前班卡 {card_id}（原桌 {table_id}）未完成有效返还核对；相关桌不得直接接手",
            opened_at=at,
            slot=slot,
            actor_id=actor_id,
        )
        self.holds.append(hold)
        self._emit("missing.alert_opened", actor_id=actor_id, at=at, slot=slot, week=week,
                   class_id=class_id, table_id=table_id, payload=alert.to_dict())
        self._emit("hold.opened", actor_id=actor_id, at=at, slot=slot, week=week,
                   class_id=class_id, table_id=table_id, payload=hold.to_dict())
        return alert, hold

    def record_return_pile_finding(
        self,
        *,
        alert_id: str,
        found_at: str,
        location: str,
        scanned_card_id: str,
        scanned_table: str,
        actor_id: str = ROLE_DUTY,
    ) -> ReturnPileFinding:
        self.require_person(actor_id, ROLE_DUTY)
        alert = self.alerts.get(alert_id)
        if alert is None:
            raise TrainingDeskError(f"unknown alert {alert_id!r}")
        finding_id, signature = self._signed_record(
            "FIND",
            {
                "alert_id": alert_id,
                "found_at": found_at,
                "location": location,
                "scanned_card_id": scanned_card_id,
                "scanned_table": scanned_table,
                "actor_id": actor_id,
            },
        )
        finding = ReturnPileFinding(
            finding_id=finding_id,
            alert_id=alert_id,
            found_at=found_at,
            location=location,
            scanned_card_id=scanned_card_id,
            scanned_table=scanned_table,
            actor_id=actor_id,
            signature=signature,
        )
        self.findings[finding_id] = finding
        self._emit("return_pile.found", actor_id=actor_id, at=found_at, slot=alert.slot,
                   class_id=alert.class_id, table_id=scanned_table,
                   payload=finding.to_dict())
        return finding

    def match_recovery(
        self,
        finding_id: str,
        *,
        matched_at: str,
        actor_id: str = ROLE_DUTY,
        deadline: str = "10:00",
    ) -> RecoveryMatch:
        self.require_person(actor_id, ROLE_DUTY)
        finding = self.findings.get(finding_id)
        if finding is None:
            raise TrainingDeskError(f"unknown finding {finding_id!r}")
        alert = self.alerts[finding.alert_id]
        expected_card = self.cards[alert.card_id]
        card_number_match = finding.scanned_card_id == alert.card_id == expected_card.card_id
        table_match = finding.scanned_table == alert.table_id == expected_card.assigned_table
        before_deadline = minute_of_day(matched_at) <= minute_of_day(deadline)
        if not (card_number_match and table_match):
            self._emit(
                "recovery.match_failed",
                actor_id=actor_id,
                at=matched_at,
                class_id=alert.class_id,
                table_id=finding.scanned_table,
                payload={"finding_id": finding_id, "alert": alert.to_dict(), "card_number_match": card_number_match, "table_match": table_match},
            )
            raise RecoveryMatchError(
                f"found card {finding.scanned_card_id} at table mark {finding.scanned_table} "
                f"does not match alert {alert.alert_id}: expected card {alert.card_id} / table {alert.table_id}"
            )
        if not before_deadline:
            raise HandoverNotReady(
                f"recovery matched at {matched_at}, after card-issuance deadline {deadline}"
            )
        recovery_id, signature = self._signed_record(
            "REC",
            {
                "finding_id": finding_id,
                "alert_id": alert.alert_id,
                "card_id": alert.card_id,
                "expected_table": alert.table_id,
                "scanned_table": finding.scanned_table,
                "found_at": finding.found_at,
                "matched_at": matched_at,
                "location": finding.location,
                "actor_id": actor_id,
                "card_number_match": card_number_match,
                "table_match": table_match,
                "before_deadline": before_deadline,
            },
        )
        match = RecoveryMatch(
            recovery_id=recovery_id,
            finding_id=finding_id,
            alert_id=alert.alert_id,
            card_id=alert.card_id,
            expected_table=alert.table_id,
            scanned_table=finding.scanned_table,
            found_at=finding.found_at,
            matched_at=matched_at,
            location=finding.location,
            actor_id=actor_id,
            card_number_match=card_number_match,
            table_match=table_match,
            before_deadline=before_deadline,
            signature=signature,
        )
        self.recoveries[recovery_id] = match
        alert.status = "matched"
        for hold in self.holds:
            if (
                hold.kind == "missing_previous_card"
                and hold.class_id == alert.class_id
                and hold.table_id == alert.table_id
                and hold.status == "open"
            ):
                hold.status = "resolved"
                hold.resolved_at = matched_at
                hold.resolution = (
                    f"返柜堆 {finding.location} 找到 {alert.card_id}；卡号与原桌 {alert.table_id} 均对上，"
                    f"于截止前完成核对"
                )
                hold.evidence_id = recovery_id
        self._emit("recovery.matched", actor_id=actor_id, at=matched_at, slot=alert.slot,
                   class_id=alert.class_id, table_id=alert.table_id, payload=match.to_dict())
        return match

    def resolve_hold(self, hold_id: str, *, at: str, resolution: str, actor_id: str, evidence_id: Optional[str] = None) -> HoldRecord:
        hold = next((h for h in self.holds if h.hold_id == hold_id), None)
        if hold is None:
            raise TrainingDeskError(f"unknown hold {hold_id!r}")
        hold.status = "resolved"
        hold.resolved_at = at
        hold.resolution = resolution
        hold.evidence_id = evidence_id
        self._emit("hold.resolved", actor_id=actor_id, at=at, class_id=hold.class_id,
                   table_id=hold.table_id, payload=hold.to_dict())
        return hold

    # -- actual returns and table confirmation ------------------------------
    def record_card_returns(
        self,
        *,
        week: str,
        class_id: str,
        table_id: str,
        card_ids: Sequence[str],
        actor_id: str,
        at: str,
        location: str = "CAB-01",
        condition: str = "ok",
    ) -> CardReturnRecord:
        self.require_person(actor_id)
        ids = tuple(card_ids)
        if not ids:
            raise TrainingDeskError("a return batch must contain at least one card")
        for card_id in ids:
            if card_id not in self.cards:
                raise TrainingDeskError(f"unknown returned card {card_id!r}")
            if card_id in self._returned_card_ids:
                raise TrainingDeskError(f"card {card_id!r} already has a return record")
        return_id, signature = self._signed_record(
            "RET",
            {
                "week": week,
                "class_id": class_id,
                "table_id": table_id,
                "card_ids": list(ids),
                "actor_id": actor_id,
                "returned_at": at,
                "location": location,
                "condition": condition,
            },
        )
        record = CardReturnRecord(
            return_id=return_id,
            week=week,
            class_id=class_id,
            table_id=table_id,
            card_ids=ids,
            actor_id=actor_id,
            returned_at=at,
            location=location,
            condition=condition,
            signature=signature,
        )
        self.returns.append(record)
        self._returned_card_ids.update(ids)
        self._emit("cards.returned", actor_id=actor_id, at=at, class_id=class_id,
                   table_id=table_id, payload=record.to_dict())
        return record

    def confirm_table_handover(
        self,
        *,
        next_class_id: str,
        table_id: str,
        actor_id: str,
        slot: int,
        at: str,
        returned_card_ids: Sequence[str],
        issuable_card_ids: Sequence[str],
        tray_ids: Sequence[str] = (),
        recovery_ids: Sequence[str] = (),
        cutoff: str = "10:00",
    ) -> TableConfirmation:
        state = self.handovers.get(next_class_id)
        if state is None:
            raise HandoverNotReady(f"class {next_class_id!r} has no opened handover")
        if state.service != SERVICE_SHARED:
            raise TrainingDeskError(
                f"table confirmation is only used by {SERVICE_SHARED!r}; active service is {state.service!r}"
            )
        teacher = self.require_person(actor_id, ROLE_TEACHER)
        if slot != state.desk_sign_slot:
            raise AuthorityError(
                f"desk-by-desk teacher {teacher.person_id} is only available in slot {state.desk_sign_slot}; "
                f"got slot {slot}"
            )
        if minute_of_day(at) > minute_of_day(cutoff):
            raise AuthorityError(f"table confirmation at {at} is after issuance cutoff {cutoff}")

        returned = tuple(returned_card_ids)
        issuable = tuple(issuable_card_ids)
        trays = [self.trays[t] for t in tray_ids]
        for tray in trays:
            if tray.class_id != next_class_id or tray.table_id != table_id:
                raise TrainingDeskError(f"tray {tray.tray_id!r} does not belong to {next_class_id}/{table_id}")
            if not tray.safety.safe or not tray.signature:
                raise TraySafetyError(tray.tray_id, tray.safety)

        for card_id in returned + issuable:
            if card_id not in self.cards:
                raise TrainingDeskError(f"confirmation references unknown card {card_id!r}")

        blockers: List[str] = []
        unresolved_alerts: List[str] = []
        if state.previous_class_id:
            for alert in self.alerts.values():
                if (
                    alert.class_id == state.previous_class_id
                    and alert.table_id == table_id
                    and alert.status == "open"
                ):
                    unresolved_alerts.append(alert.alert_id)
            if unresolved_alerts:
                blockers.append(f"unresolved missing-card alerts: {unresolved_alerts}")

            if state.previous_deck_id and state.previous_deck_id in self.decks:
                expected_returned = tuple(
                    c.card_id
                    for c in self.cards.values()
                    if c.deck_id == state.previous_deck_id and c.assigned_table == table_id
                )
                missing_return = sorted(set(expected_returned) - set(returned))
                extra_return = sorted(set(returned) - set(expected_returned))
                if missing_return:
                    blockers.append(f"previous-deck cards not confirmed returned: {missing_return}")
                if extra_return:
                    blockers.append(f"returned cards not on this table's previous manifest: {extra_return}")
                not_recorded = sorted(cid for cid in returned if cid not in self._returned_card_ids)
                if not_recorded:
                    blockers.append(f"returned cards lack return records: {not_recorded}")

        if state.next_deck_id and state.next_deck_id in self.decks:
            expected_issue = tuple(
                c.card_id
                for c in self.cards.values()
                if c.deck_id == state.next_deck_id and c.assigned_table == table_id
            )
            missing_issue = sorted(set(expected_issue) - set(issuable))
            extra_issue = sorted(set(issuable) - set(expected_issue))
            if missing_issue:
                blockers.append(f"next-deck cards not included in issuance: {missing_issue}")
            if extra_issue:
                blockers.append(f"issuable cards not on this table's next manifest: {extra_issue}")

        if not trays:
            blockers.append("no signed seat tray attached to table confirmation")
        for recovery_id in recovery_ids:
            if recovery_id not in self.recoveries:
                blockers.append(f"unknown recovery {recovery_id!r}")

        effective = not blockers
        reason = "all returns, recoveries, manifests and seat trays verified" if effective else "; ".join(blockers)
        confirmation_id, signature = self._signed_record(
            "CONF",
            {
                "next_class_id": next_class_id,
                "previous_class_id": state.previous_class_id,
                "table_id": table_id,
                "actor_id": actor_id,
                "slot": slot,
                "at": at,
                "returned_card_ids": list(returned),
                "issuable_card_ids": list(issuable),
                "tray_ids": list(tray_ids),
                "recovery_ids": list(recovery_ids),
                "effective": effective,
                "reason": reason,
            },
        )
        confirmation = TableConfirmation(
            confirmation_id=confirmation_id,
            next_class_id=next_class_id,
            previous_class_id=state.previous_class_id,
            table_id=table_id,
            actor_id=actor_id,
            slot=slot,
            at=at,
            returned_card_ids=returned,
            issuable_card_ids=issuable,
            tray_ids=tuple(t.tray_id for t in trays),
            recovery_ids=tuple(recovery_ids),
            effective=effective,
            reason=reason,
            signature=signature,
        )
        self.confirmations.setdefault(next_class_id, []).append(confirmation)
        self._emit("table.confirmation", actor_id=actor_id, at=at, slot=slot, class_id=next_class_id,
                   table_id=table_id, payload=confirmation.to_dict())
        if not effective:
            hold = HoldRecord(
                hold_id=self._new_id("HOLD"),
                week=self.schedules.get(next_class_id).week if next_class_id in self.schedules else self.config.week_id,
                class_id=next_class_id,
                table_id=table_id,
                kind="incomplete_table_confirmation",
                reason=reason,
                opened_at=at,
                slot=slot,
                actor_id=actor_id,
            )
            self.holds.append(hold)
            self._emit("hold.opened", actor_id=actor_id, at=at, slot=slot, class_id=next_class_id,
                       table_id=table_id, payload=hold.to_dict())
        return confirmation

    def get_confirmation(self, confirmation_id: str) -> TableConfirmation:
        for confs in self.confirmations.values():
            for conf in confs:
                if conf.confirmation_id == confirmation_id:
                    return conf
        raise TrainingDeskError(f"unknown table confirmation {confirmation_id!r}")

    # -- issuance / answers -------------------------------------------------
    def issue_seat_cards(
        self,
        *,
        week: str,
        class_id: str,
        table_id: str,
        seat_id: str,
        actor_id: str,
        at: str,
        tray_id: str,
        confirmation_id: Optional[str] = None,
        slot: Optional[int] = None,
    ) -> IssuanceRecord:
        teacher = self.require_person(actor_id, ROLE_TEACHER)
        tray = self.trays.get(tray_id)
        if tray is None:
            raise TrainingDeskError(f"unknown tray {tray_id!r}")
        if (tray.week, tray.class_id, tray.table_id, tray.seat_id) != (week, class_id, table_id, seat_id):
            raise TrainingDeskError("tray does not match requested issuance seat/class")
        if not tray.safety.safe:
            raise TraySafetyError(tray.tray_id, tray.safety)
        if self.cabinet.locked:
            raise HandoverNotReady(
                f"cabinet is locked for {self.cabinet.lock_service}; cannot issue cards"
            )

        confirmation: Optional[TableConfirmation] = None
        if confirmation_id is not None:
            confirmation = self.get_confirmation(confirmation_id)
            if confirmation.next_class_id != class_id or confirmation.table_id != table_id:
                raise HandoverNotReady("confirmation does not match issuance table/class")
            if not confirmation.effective:
                raise HandoverNotReady(f"table confirmation {confirmation.confirmation_id} is not effective: {confirmation.reason}")
            if tray.tray_id not in confirmation.tray_ids:
                raise HandoverNotReady("tray is not covered by the table's effective confirmation")
            if slot is None:
                slot = confirmation.slot
        else:
            # Standalone normal class: teacher authority + safe tray + free cabinet suffice.
            if class_id in self.handovers and self.handovers[class_id].service == SERVICE_SHARED:
                raise HandoverNotReady("shared-counter class requires an effective table confirmation")

        card_ids = tuple(tray.material_ids)
        for card_id in card_ids:
            card = self.cards[card_id]
            if card.assigned_table is not None and card.assigned_table != table_id:
                raise TrainingDeskError(f"card {card_id} is assigned to {card.assigned_table}, not {table_id}")
            if card.assigned_seat is not None and card.assigned_seat != seat_id:
                raise TrainingDeskError(f"card {card_id} is assigned to {card.assigned_seat}, not {seat_id}")
            if card_id in self._issued_card_ids:
                raise TrainingDeskError(f"card {card_id!r} has already been issued")

        card_version = self.cards[card_ids[0]].version if card_ids else "v1"
        issuance_id, signature = self._signed_record(
            "ISS",
            {
                "week": week,
                "class_id": class_id,
                "table_id": table_id,
                "seat_id": seat_id,
                "student_id": tray.student_id,
                "roster_version": tray.roster_version,
                "card_version": card_version,
                "card_ids": list(card_ids),
                "tray_id": tray.tray_id,
                "confirmation_id": confirmation_id,
                "actor_id": actor_id,
                "issued_at": at,
                "slot": slot,
            },
        )
        issuance = IssuanceRecord(
            issuance_id=issuance_id,
            week=week,
            class_id=class_id,
            table_id=table_id,
            seat_id=seat_id,
            student_id=tray.student_id,
            roster_version=tray.roster_version,
            card_version=card_version,
            card_ids=card_ids,
            tray_id=tray.tray_id,
            confirmation_id=confirmation_id,
            actor_id=actor_id,
            issued_at=at,
            slot=slot,
            signature=signature,
        )
        self.issuances.append(issuance)
        self._issued_card_ids.update(card_ids)
        self._emit("cards.issued", actor_id=actor_id, at=at, slot=slot, week=week, class_id=class_id,
                   table_id=table_id, seat_id=seat_id, payload=issuance.to_dict())
        return issuance

    def record_answer_slip(
        self,
        *,
        week: str,
        class_id: str,
        table_id: str,
        seat_id: str,
        card_ids: Sequence[str],
        responses: Mapping[str, Any],
        submitted_at: str,
        seat_token: Optional[str] = None,
        actor_id: str = "anonymous-student",
    ) -> AnswerSlip:
        ids = tuple(card_ids)
        issued_here = [
            iss for iss in self.issuances
            if iss.class_id == class_id and iss.table_id == table_id and iss.seat_id == seat_id
        ]
        issued_cards = {cid for iss in issued_here for cid in iss.card_ids}
        unknown = [cid for cid in ids if cid not in issued_cards]
        if unknown:
            raise TrainingDeskError(f"answer slip references cards not issued to this seat: {unknown}")
        token = seat_token or f"ANON-{class_id}-{table_id}-{seat_id}"
        slip_id, signature = self._signed_record(
            "ANS",
            {
                "week": week,
                "class_id": class_id,
                "table_id": table_id,
                "seat_id": seat_id,
                "seat_token": token,
                "card_ids": list(ids),
                "responses": dict(responses),
                "submitted_at": submitted_at,
                "actor_id": actor_id,
                "anonymous": True,
            },
        )
        slip = AnswerSlip(
            slip_id=slip_id,
            week=week,
            class_id=class_id,
            table_id=table_id,
            seat_id=seat_id,
            seat_token=token,
            card_ids=ids,
            responses=dict(responses),
            submitted_at=submitted_at,
            actor_id=actor_id,
            signature=signature,
        )
        self.answer_slips.append(slip)
        self._emit("answer.submitted", actor_id=actor_id, at=submitted_at, week=week, class_id=class_id,
                   table_id=table_id, seat_id=seat_id, payload=slip.to_dict())
        return slip

    def reconcile_class(self, class_id: str) -> Dict[str, Any]:
        issued = [cid for iss in self.issuances if iss.class_id == class_id for cid in iss.card_ids]
        returned: set[str] = set()
        for record in self.returns:
            if record.class_id == class_id:
                returned.update(record.card_ids)
        outstanding = sorted(set(issued) - returned)
        return {
            "class_id": class_id,
            "issued_count": len(issued),
            "unique_issued_count": len(set(issued)),
            "returned_count": len([cid for cid in issued if cid in returned]),
            "outstanding_card_ids": outstanding,
            "complete": not outstanding,
        }

    # -- sealed cabinet service --------------------------------------------
    def start_sealed_inventory(
        self,
        *,
        previous_class_id: str,
        actor_id: str,
        at: str,
        start_slot: int = 3,
        duration_slots: int = 2,
    ) -> InventoryCount:
        self.require_person(actor_id, ROLE_TA)
        end_slot = start_slot + duration_slots - 1
        if start_slot not in self.calendar or end_slot not in self.calendar:
            raise TrainingDeskError("inventory window does not fit the grid")
        self.cabinet.acquire_counting_lock(
            service=SERVICE_SEALED,
            class_id=previous_class_id,
            start_slot=start_slot,
            end_slot=end_slot,
        )
        inventory_id = self._new_id("INV")
        # A counting record is created at start; completion replaces the stored final record.
        inventory = InventoryCount(
            inventory_id=inventory_id,
            previous_class_id=previous_class_id,
            cabinet_id=self.cabinet.cabinet_id,
            start_slot=start_slot,
            end_slot=end_slot,
            counted_card_ids=(),
            missing_card_ids=(),
            counted_at=at,
            actor_id=actor_id,
            signature="",
        )
        self.inventories[inventory_id] = inventory
        self._emit("sealed_inventory.started", actor_id=actor_id, at=at, slot=start_slot,
                   class_id=previous_class_id, payload={"inventory_id": inventory_id, "window": [start_slot, end_slot]})
        return inventory

    def complete_sealed_inventory(
        self,
        inventory_id: str,
        *,
        counted_card_ids: Sequence[str],
        actor_id: str,
        at: str,
        slot: int,
        receiver_id: str,
    ) -> SealedHandover:
        self.require_person(actor_id, ROLE_TA)
        inventory = self.inventories.get(inventory_id)
        if inventory is None:
            raise TrainingDeskError(f"unknown inventory {inventory_id!r}")
        expected = [c.card_id for c in self.cards.values() if c.deck_id == f"DECK-{inventory.previous_class_id}-v1"]
        # The canonical decks use DECK-<class>-v1; also accept all cards whose class deck matches.
        if not expected:
            expected = [c.card_id for d in self.decks.values() if d.class_id == inventory.previous_class_id for c in d.card_ids]
        counted = tuple(counted_card_ids)
        missing = tuple(sorted(set(expected) - set(counted)))
        if slot != inventory.end_slot:
            raise TrainingDeskError(f"inventory must complete in end slot {inventory.end_slot}, got {slot}")
        final_payload = {
            "inventory_id": inventory_id,
            "previous_class_id": inventory.previous_class_id,
            "counted_card_ids": list(counted),
            "missing_card_ids": list(missing),
            "counted_at": at,
            "actor_id": actor_id,
        }
        inventory_sig = sign_payload(final_payload)
        final_inventory = InventoryCount(
            inventory_id=inventory_id,
            previous_class_id=inventory.previous_class_id,
            cabinet_id=inventory.cabinet_id,
            start_slot=inventory.start_slot,
            end_slot=inventory.end_slot,
            counted_card_ids=counted,
            missing_card_ids=missing,
            counted_at=at,
            actor_id=actor_id,
            signature=inventory_sig,
        )
        self.inventories[inventory_id] = final_inventory
        seal_id, seal_signature = self._signed_record(
            "SEAL",
            {"inventory": final_payload, "receiver_id": receiver_id},
        )
        seal_hash = sign_payload({"inventory": final_payload, "seal_id": seal_id})
        self.cabinet.seal(seal_id, seal_hash)
        sealed = SealedHandover(
            seal_id=seal_id,
            inventory_id=inventory_id,
            cabinet_id=self.cabinet.cabinet_id,
            seal_hash=seal_hash,
            sealed_at=at,
            slot=slot,
            sealer_id=actor_id,
            receiver_id=receiver_id,
            received_at=None,
            received=False,
            signature=seal_signature,
        )
        self.seals[seal_id] = sealed
        self._emit("sealed_inventory.completed", actor_id=actor_id, at=at, slot=slot,
                   class_id=inventory.previous_class_id, payload={
                       "inventory": final_inventory.to_dict(), "seal": sealed.to_dict()})
        return sealed

    def receive_sealed_cabinet(self, seal_id: str, *, receiver_id: str, at: str) -> SealedHandover:
        receiver = self.require_person(receiver_id, ROLE_TA)
        sealed = self.seals.get(seal_id)
        if sealed is None:
            raise TrainingDeskError(f"unknown seal {seal_id!r}")
        if not self.cabinet.seal_id == seal_id or self.cabinet.seal_hash != sealed.seal_hash:
            raise HandoverNotReady("cabinet seal verification failed")
        received = replace(sealed, received_at=at, received=True, receiver_id=receiver.person_id)
        self.seals[seal_id] = received
        self.cabinet.release()
        self._emit("sealed_cabinet.received", actor_id=receiver_id, at=at, payload=received.to_dict())
        return received

    # -- traceability / reporting -------------------------------------------
    def trace_card(self, card_id: str) -> Dict[str, Any]:
        card = self.cards.get(card_id)
        if card is None:
            raise TrainingDeskError(f"unknown card {card_id!r}")
        return {
            "card": card.to_dict(),
            "decks": [d.to_dict() for d in self.decks.values() if card_id in d.card_ids],
            "trays": [t.to_dict() for t in self.trays.values() if card_id in t.material_ids],
            "issuances": [i.to_dict() for i in self.issuances if card_id in i.card_ids],
            "answer_slips": [s.to_dict() for s in self.answer_slips if card_id in s.card_ids],
            "returns": [r.to_dict() for r in self.returns if card_id in r.card_ids],
            "recovery": [m.to_dict() for m in self.recoveries.values() if m.card_id == card_id],
            "alerts": [a.to_dict() for a in self.alerts.values() if a.card_id == card_id],
        }

    def audit_summary(self) -> Dict[str, Any]:
        return {
            "room_id": self.room_id,
            "events": len(self.events),
            "cards": len(self.cards),
            "decks": len(self.decks),
            "roster_versions": {cid: len(versions) for cid, versions in self.rosters.items()},
            "trays_signed": len(self.trays),
            "trays_blocked": len(self.blocked_trays),
            "confirmations": {cid: len(confs) for cid, confs in self.confirmations.items()},
            "issuances": len(self.issuances),
            "answer_slips": len(self.answer_slips),
            "return_batches": len(self.returns),
            "holds": [h.to_dict() for h in self.holds],
            "schedule_changes": [c.to_dict() for c in self.schedule_changes],
            "blocked_changes": [b.to_dict() for b in self.blocked_changes],
            "sealed_handovers": [s.to_dict() for s in self.seals.values()],
            "event_log": [e.to_dict() for e in self.events],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.audit_summary(), ensure_ascii=False, indent=indent)
