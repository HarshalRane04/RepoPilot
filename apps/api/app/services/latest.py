"""Select the latest row per parent without hydrating historical payloads."""

from sqlalchemy import func, select


def latest_ids(model, parent, timestamp, *conditions):
    ranked = select(
        model.id,
        func.row_number().over(partition_by=parent, order_by=(timestamp.desc(), model.id.desc())).label("position"),
    ).where(*conditions).subquery()
    return select(ranked.c.id).where(ranked.c.position == 1)
