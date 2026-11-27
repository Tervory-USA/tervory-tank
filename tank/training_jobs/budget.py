"""Spend quoted and reserved by both the scheduler and the HF Jobs submitter."""
from decimal import Decimal, InvalidOperation
import os

PER_DAY = 'TERVOR_SPEND_MAX_USD_PER_DAY'
PER_RUN = 'TERVOR_SPEND_MAX_USD_PER_RUN'


def money(name: str) -> Decimal:
    try:
        value = Decimal(os.environ[name])
    except (KeyError, InvalidOperation):
        raise ValueError(f'{name} must be a positive USD amount') from None
    if not value.is_finite() or value <= 0:
        raise ValueError(f'{name} must be a positive USD amount')
    return value


async def spent(conn, tenant) -> tuple[Decimal, Decimal]:
    """All-time and today's (UTC, database clock) training spend, billed or reserved."""
    row = await conn.fetchrow('''SELECT coalesce(sum(coalesce(actual_usd,estimated_usd)),0) AS total,
        coalesce(sum(coalesce(actual_usd,estimated_usd)) FILTER (WHERE
            (created_at AT TIME ZONE 'UTC')::date=(now() AT TIME ZONE 'UTC')::date),0) AS today
        FROM tank.training_jobs WHERE tenant_id=$1''', tenant)
    return Decimal(row['total']), Decimal(row['today'])
