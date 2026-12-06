from dataclasses import dataclass

from air.credits import get_frame_credit
from air.desk_link import notify_qualification
from air.eligibility import read_air_exclusions, select_air_candidate
from air.ledger import append_air_event
from air.receipts import find_delivery_result, get_air_receipt, record_delivery_result
from buffer.queue import get_delivery, list_unsettled_deliveries, reserve_delivery, settle_delivery
from source.program import get_program
from source.storage import ServiceError


class PendingTick(Exception):
    """A /tick cannot commit because an earlier delivery is still unverified."""

    def __init__(self, program_id, delivery_id):
        super().__init__(f'delivery {delivery_id} is pending verification')
        self.program_id = program_id
        self.delivery_id = delivery_id


def find_blocking_delivery(db, program_id, delivery_id):
    """Earlier reservation without a committed result blocks queue jumping.

    A delivery that has a ``delivery_results`` row already produced its first
    receipt (played or empty); a reserved-only delivery is still 待核 and
    later deliveries of the same program must wait instead of airing later
    source frames ahead of it.
    """
    row = db.execute(
        'SELECT d.delivery_id FROM deliveries d '
        'WHERE d.program_id = ? AND d.delivery_id <> ? '
        'AND NOT EXISTS (SELECT 1 FROM delivery_results r '
        '                 WHERE r.delivery_id = d.delivery_id) '
        'ORDER BY d.planned_tick ASC, d.rowid ASC LIMIT 1',
        (program_id, delivery_id),
    ).fetchone()
    return row['delivery_id'] if row is not None else None


def reserve_air(workspace, program_id, delivery_id):
    with workspace.transaction(write=True) as db:
        program = get_program(db, program_id)
        existing = get_delivery(db, program_id, delivery_id)
        if existing is not None:
            return existing
        aired, omitted = read_air_exclusions(db, program_id)
        delivery = reserve_delivery(db, program, delivery_id, aired, omitted)
        pilot_binding = None
        if delivery.queued_source is not None:
            pilot_binding = get_frame_credit(db, program_id, delivery.queued_source)
        desk_base_url = getattr(workspace, 'desk_base_url', None)
    if pilot_binding is not None:
        # Best-effort: tell the credit desk that the frame's broadcast
        # qualification has been claimed.  Failure must never block the
        # radio; the desk also re-checks state over HTTP.
        notify_qualification(desk_base_url, delivery)
    return delivery


def _require_delivery(db, program_id, delivery_id):
    delivery = get_delivery(db, program_id, delivery_id)
    if delivery is None:
        raise ServiceError(404, 'unknown_delivery', 'delivery has not been reserved')
    return delivery


def commit_delivery(workspace, program_id, delivery_id):
    with workspace.transaction(write=True) as db:
        delivery = _require_delivery(db, program_id, delivery_id)
        previous = find_delivery_result(db, delivery)
        if previous is not None:
            return previous
        program = get_program(db, program_id)
        readiness = select_air_candidate(db, program, delivery)
        event = None
        if readiness.candidate is not None:
            binding = get_frame_credit(db, program_id, readiness.candidate.source_sequence)
            credit = binding.credit if binding is not None else None
            change_id = binding.change_id if binding is not None else None
            event = append_air_event(db, delivery, readiness.candidate, credit, change_id)
        return record_delivery_result(db, delivery, event, readiness.next_due_tick)


def acknowledge_delivery(workspace, program_id, delivery_id):
    with workspace.transaction(write=True) as db:
        delivery = _require_delivery(db, program_id, delivery_id)
        receipt = get_air_receipt(db, delivery)
        settle_delivery(db, delivery, receipt.status)
        return receipt


def advance_air(workspace, program_id, delivery_id):
    with workspace.transaction() as db:
        blocker = find_blocking_delivery(db, program_id, delivery_id)
    if blocker is not None:
        raise PendingTick(program_id, delivery_id)
    reserve_air(workspace, program_id, delivery_id)
    commit_delivery(workspace, program_id, delivery_id)
    return acknowledge_delivery(workspace, program_id, delivery_id)


def list_unsettled_air_deliveries(db, program_id):
    unsettled = []
    for delivery in list_unsettled_deliveries(db, program_id):
        receipt = find_delivery_result(db, delivery)
        if receipt is None:
            unsettled.append(delivery)
        else:
            settle_delivery(db, delivery, receipt.status)
    return tuple(unsettled)
