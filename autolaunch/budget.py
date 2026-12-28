"""How many ad sets may launch today. Money is the limit, not only the count."""
import math


def booked(rows, live, spent_yesterday, has_spent, minor_units):
    """Money the robot's own ad sets may still add on top of yesterday's spend.

    An ad set that is on may spend its whole budget, so the unspent part is booked. One that is off and has never
    spent is waiting for a human and is booked in full. Off after spending, archived or deleted: nothing.
    -> (money, the rows that are waiting)
    """
    money, waiting = 0.0, []
    for r in rows:
        now = live.get(r['adset_id'])
        if r['status'] != 'created':              # outcome unknown: assume the worst
            money += r['budget']
        elif now:
            budget = int(now['daily_budget']) / minor_units if now.get('daily_budget') else r['budget']
            off = now['effective_status'] in ('PAUSED', 'CAMPAIGN_PAUSED')
            if not off:
                money += max(0.0, budget - spent_yesterday.get(r['adset_id'], 0))
            elif not has_spent(r['adset_id']):
                money += budget
                waiting.append(r)
    return money, waiting


def groups_allowed(cfg, yesterday_spend, booked_money, made_today):
    """room = cap - yesterday's spend - what our ad sets may still add"""
    lim, one = cfg['limits'], cfg['launch']['adset_budget']
    room = lim['daily_spend_cap'] - yesterday_spend - booked_money
    by_money = max(0, math.floor(room / one + 1e-9))
    by_count = max(0, lim['groups_per_day'] - made_today)
    return {'groups': min(by_money, by_count), 'room': round(room, 2),
            'why': 'spend cap' if by_money < by_count else 'ad sets per day'}
