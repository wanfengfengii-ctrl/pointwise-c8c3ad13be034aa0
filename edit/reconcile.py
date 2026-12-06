from edit.receipts import get_cut_receipt, store_cut_receipt


def reconcile_cut(workspace, cut_link, program_id, cut_id, *, submit=False):
    with workspace.transaction() as db:
        current = get_cut_receipt(db, program_id, cut_id)
    if current.order.status == 'formal':
        return current
    try:
        if submit:
            outcome = cut_link.apply(program_id, cut_id, current.order.interval)
        else:
            outcome = cut_link.lookup(program_id, cut_id)
    except (ConnectionError, TimeoutError):
        outcome = None
    if outcome is None:
        with workspace.transaction() as db:
            return get_cut_receipt(db, program_id, cut_id)
    with workspace.transaction(write=True) as db:
        return store_cut_receipt(db, program_id, cut_id, outcome)
