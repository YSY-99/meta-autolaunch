"""Picks creatives and composes ad sets. Pure functions: no network, no database, easy to test."""
import datetime as dt
import random
from collections import Counter
from dataclasses import dataclass


OPEN = ('reserved', 'activating')
OFF = ('PAUSED', 'ADSET_PAUSED', 'ARCHIVED', 'DELETED')    # not CAMPAIGN_PAUSED: the campaign may be resumed


@dataclass
class Group:
    cell: str
    lane: str
    media: str
    source: str              # score | random
    items: list
    account: str = ''


def eligible(c, history, recent, day, rules, look):
    """-> (may it launch, reason if not).

    history: past attempts of this creative in this cell, oldest first.
    recent: {(key, cell): spend in the duplicate window}.
    look(attempt): {ad_id: (effective status, lifetime spend)}, read from Meta only when a retry is possible.
    """
    if any(b.lower() in c.key.lower() for b in rules['banned']):
        return False, 'banned'
    if recent.get((c.key, c.cell), 0) >= rules['duplicate_spend']:
        return False, 'already running'
    if any(h['status'] in OPEN for h in history):
        return False, 'last launch not settled'
    done = [h for h in history if h['status'] == 'created']
    if not done:
        return True, ''
    if len(done) >= rules['max_attempts']:
        return False, 'no attempts left'
    if (day - dt.date.fromisoformat(done[-1]['day'])).days < rules['retry_after_days']:
        return False, 'too early to judge'
    for h in done:
        status, spend = look(h).get(h['ad_id'], ('', 0))
        if spend >= rules['retry_below']:
            return False, 'already tested'
        if not status:
            return False, 'old ad not found in Meta'
        if status not in OFF:
            return False, {'DISAPPROVED': 'rejected by Meta', 'CAMPAIGN_PAUSED': 'campaign paused'}.get(status, 'still on')
        if not spend:
            return False, 'waiting to be turned on'
    return True, ''


def _take(pool, size):
    """First `size` creatives from the pool, never two of one concept."""
    out, concepts = [], set()
    for c in pool:
        if c.concept not in concepts:
            out.append(c)
            concepts.add(c.concept)
            if len(out) == size:
                break
    return out


def compose(cands, attempts, lanes, size, min_size, explore_share, seed):
    """All ad sets of a cell in launch order.

    Lanes go strictly in order. Within a lane: fewest attempts first, then by score.
    Some ad sets are filled at random, otherwise creatives with a wrongly low score never get tested.
    The seed makes it repeatable: same day, same plan.
    """
    rng = random.Random(seed)
    out = []
    for lane in lanes:
        pools = {}
        for c in cands:
            if c.lane == lane:
                pools.setdefault(c.media, []).append(c)
        for p in pools.values():
            p.sort(key=lambda c: (attempts.get(c.key, 0), -c.score, c.key))
        while True:
            ready = {m: _take(p, size) for m, p in pools.items()}
            ready = {m: g for m, g in ready.items() if len(g) >= min_size}
            if not ready:
                break
            draw = rng.random() < explore_share
            # media: whichever has the stronger best creative; random when drawing
            media = (rng.choice(sorted(ready)) if draw else
                     min(ready, key=lambda m: (attempts.get(ready[m][0].key, 0), -ready[m][0].score, m)))
            items = ready[media]
            if draw:
                mixed = pools[media][:]
                rng.shuffle(mixed)
                items = _take(mixed, size)
            used = {c.key for c in items}
            pools[media] = [c for c in pools[media] if c.key not in used]
            out.append(Group(items[0].cell, lane, media, 'random' if draw else 'score', items))
    return out


def share_out(total, weights, capacity, recent=None):
    """Splits the day's slots by cell weight. What a cell cannot fill goes to the others.

    recent: {cell: ad sets launched lately}, so with few slots a day the cells take turns.
    """
    got, recent = Counter(), recent or {}
    for _ in range(max(0, total)):
        free = [k for k in weights if weights[k] > 0 and got[k] < capacity.get(k, 0)]
        if not free:
            break
        got[min(free, key=lambda k: ((recent.get(k, 0) + got[k] + 1) / weights[k], k))] += 1
    return dict(got)
