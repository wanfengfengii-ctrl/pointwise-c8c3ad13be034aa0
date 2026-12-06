from air.eligibility import read_air_exclusions, select_air_candidate
from air.ledger import append_air_event
from air.receipts import find_delivery_result, get_air_receipt, record_delivery_result
from buffer.queue import get_delivery, list_unsettled_deliveries, reserve_delivery, settle_delivery
from source.program import get_program
from source.storage import ServiceError


def reserve_air(workspace, program_id, delivery_id):
    with workspace.transaction(write=True) as db:
        program = get_program(db, program_id)
        existing = get_delivery(db, program_id, delivery_id)
        if existing is not None:
            return existing
        aired, omitted = read_air_exclusions(db, program_id)
        return reserve_delivery(db, program, delivery_id, aired, omitted)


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
            event = append_air_event(db, delivery, readiness.candidate)
        return record_delivery_result(db, delivery, event, readiness.next_due_tick)


def acknowledge_delivery(workspace, program_id, delivery_id):
    with workspace.transaction(write=True) as db:
        delivery = _require_delivery(db, program_id, delivery_id)
        receipt = get_air_receipt(db, delivery)
        settle_delivery(db, delivery, receipt.status)
        return receipt


def advance_air(workspace, program_id, delivery_id):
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
