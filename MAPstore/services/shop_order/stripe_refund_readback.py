"""Bind API refund facts to the cumulative amount of a verified Stripe event."""
import time
from MAPstore.backend.platform_services.stripe_shop import StripeShopClient


async def refunds_for_signed_charge(event: dict) -> list[dict]:
    """Recover omitted refund details without trusting a cumulative total alone.

    Stripe returns newest first. Only the oldest-first prefix totaling the
    signed charge amount is eligible, so a later refund cannot be attributed
    to an earlier webhook. Unknown/pending statuses and incomplete pagination
    fail closed before any Order money mutation.
    """
    return await _refunds_for_charge(event['data']['object'], event.get('created'),
                                     event.get('livemode'))


async def refunds_for_verified_refund(event: dict) -> tuple[dict, list[dict]]:
    """Read the current Charge and prove the signed individual refund belongs.

    This is provider API read-back, not an invented signed Charge event.
    The signed Refund id/amount must occur in the verified provider history.
    """
    obj = event['data']['object']
    if obj.get('status') != 'succeeded' or not isinstance(obj.get('charge'), str):
        raise RuntimeError('signed Stripe refund is not settled')
    charge = await StripeShopClient().get_charge(obj['charge'])
    if (charge.get('id') != obj['charge']
            or charge.get('payment_intent') != obj.get('payment_intent')
            or charge.get('livemode') is not event.get('livemode')
            or str(charge.get('currency', '')).upper() != str(obj.get('currency', '')).upper()):
        raise RuntimeError('Stripe charge does not match signed refund')
    rows = await _refunds_for_charge(charge, int(time.time()), event.get('livemode'))
    matches = [r for r in rows if r['id'] == obj.get('id') and r['amount'] == obj.get('amount')]
    if len(matches) != 1:
        raise RuntimeError('Stripe history does not contain signed refund')
    return charge, rows


async def _refunds_for_charge(obj: dict, created, livemode) -> list[dict]:
    charge = obj.get('id')
    intent = obj.get('payment_intent')
    currency = obj.get('currency')
    total = obj.get('amount_refunded')
    if (not isinstance(charge, str) or not charge.startswith('ch_')
            or not isinstance(intent, str) or not intent.startswith('pi_')
            or not isinstance(total, int) or isinstance(total, bool) or total <= 0
            or not isinstance(created, int) or isinstance(created, bool)
            or not isinstance(livemode, bool)):
        raise RuntimeError('signed Stripe charge evidence is incomplete')
    rows, seen, cursor = [], set(), ''
    client = StripeShopClient()
    for _ in range(10):
        page = await client.list_charge_refunds(charge, starting_after=cursor)
        data = page.get('data')
        if not isinstance(data, list) or not isinstance(page.get('has_more'), bool):
            raise RuntimeError('Stripe refund list is incomplete')
        for row in data:
            if (not isinstance(row, dict) or not isinstance(row.get('id'), str)
                    or not row['id'].startswith('re_') or row['id'] in seen
                    or row.get('charge') != charge or row.get('payment_intent') != intent
                    or str(row.get('currency', '')).upper() != str(currency).upper()
                    or row.get('status') not in {'succeeded', 'failed', 'canceled'}
                    or not isinstance(row.get('amount'), int) or isinstance(row['amount'], bool)
                    or row['amount'] <= 0 or not isinstance(row.get('created'), int)
                    or isinstance(row['created'], bool)):
                raise RuntimeError('Stripe refund facts do not match signed charge')
            seen.add(row['id'])
            rows.append(row)
        if not page['has_more']:
            break
        if not data:
            raise RuntimeError('Stripe refund pagination is incomplete')
        cursor = data[-1]['id']
    else:
        raise RuntimeError('Stripe refund pagination limit exceeded')
    cumulative, results = 0, []
    for row in reversed(rows):
        if row['status'] != 'succeeded':
            continue
        if row['created'] > created:
            break
        cumulative += row['amount']
        results.append({'id': row['id'], 'amount': row['amount'], 'cumulative': cumulative})
        if cumulative == total:
            return results
        if cumulative > total:
            break
    raise RuntimeError('Stripe refund list does not prove signed cumulative amount')
