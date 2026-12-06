from edit.orders import find_cut_order, register_cut_order
from edit.reconcile import reconcile_cut
from edit.selection import select_cut_frames
from source.program import get_program
from source.ranges import parse_source_range
from source.storage import ServiceError, identifier


def submit_cut(workspace, cut_link, program_id, cut_id, start, stop):
    identifier(cut_id, 'cut_id')
    interval = parse_source_range(start, stop)
    with workspace.transaction(write=True) as db:
        program = get_program(db, program_id)
        existing = find_cut_order(db, program_id, cut_id)
        if existing is not None:
            existing.match(interval)
        else:
            if program.state != 'recording':
                raise ServiceError(409, 'editing_closed', 'program no longer accepts new cut orders')
            selection = select_cut_frames(db, program_id, interval)
            register_cut_order(db, cut_id, selection)
    return reconcile_cut(workspace, cut_link, program_id, cut_id, submit=True)
