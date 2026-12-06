from dataclasses import dataclass

from air.advance import list_unsettled_air_deliveries
from edit.orders import list_pending_cut_orders


@dataclass(frozen=True)
class CloseReadiness:
    pending_cuts: tuple[str, ...]
    pending_deliveries: tuple[str, ...]

    @property
    def ready(self):
        return not (self.pending_cuts or self.pending_deliveries)


def check_close_readiness(db, program_id):
    cut_orders = list_pending_cut_orders(db, program_id)
    deliveries = list_unsettled_air_deliveries(db, program_id)
    return CloseReadiness(tuple(order.cut_id for order in cut_orders),
                          tuple(delivery.delivery_id for delivery in deliveries))
