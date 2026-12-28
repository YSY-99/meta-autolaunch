"""One daily run: settle -> select -> budget -> place -> create -> report."""
import datetime as dt
import json
import logging
from collections import Counter, defaultdict
from zoneinfo import ZoneInfo

from . import budget, builder, catalog, config, naming, notify, placement, selection
from .config import cell_key
from .meta_client import MetaError

log = logging.getLogger(__name__)


def settle(meta, store, row):
    """Decide the fate of an ad set whose creation was interrupted. -> note for the report.

    Complete and correct: keep it. Otherwise turn it off, rename it to FAILED and free its creatives.
    """
    name, sid = row['name'], row['adset_id']
    if not sid:                      # at most an empty ad set that is off
        store.set_status(name, 'failed')
        return f'{name}: not created, creatives are back in the queue'
    try:
        if meta.adset(sid)['status'] in ('DELETED', 'ARCHIVED'):       # Meta no longer lets us change it
            store.set_status(name, 'failed', 'removed')
            return f'{name}: deleted or archived in Meta, creatives are back in the queue'
        now = builder.verify(meta, sid, json.loads(row['payload']), store.ad_keys(name))
    except builder.VerifyError as e:
        meta.update(sid, status='PAUSED', name=f'FAILED {name}')
        store.set_status(name, 'failed', str(e))
        return f'{name}: {e}. Turned off and renamed to FAILED, creatives are back in the queue'
    except MetaError as e:
        # "not found" can also mean "no access", so confirm it with the account's own list
        if not e.gone or sid in meta.adsets(row['account_id']):
            raise
        store.set_status(name, 'failed', 'deleted')
        return f'{name}: deleted in Meta, creatives are back in the queue'
    for a in meta.ads(sid):
        store.set_ad(name, a['name'], a['id'])
    store.set_status(name, 'created')
    return f'{name}: complete' + ('' if now['status'] == 'ACTIVE' else ', but off. Turn it on yourself')


def try_settle(meta, store, row, zones):
    if row['account_id'] not in zones:
        return (f'{row["name"]}: unfinished, but account {row["account_id"]} is no longer in the config. '
                'Creatives are held. Check it in Ads Manager')
    try:
        return settle(meta, store, row)
    except MetaError as e:
        if e.kind:
            raise
        return f'{row["name"]}: outcome unknown, creatives are held. Check it in Ads Manager ({e})'


def read_accounts(cfg, meta):
    """{account_id: timezone}. Refuses to run on a currency mismatch: budgets would be wrong."""
    out = {}
    for a in sorted({builder.account_id(cfg, a) for a in cfg['accounts']}):
        info = meta.account(a)
        if info['currency'] != cfg['currency']:
            raise config.ConfigError(f'account {a} uses {info["currency"]}, but the config says {cfg["currency"]}')
        out[a] = info['timezone_name']
    return out


def read_money(cfg, meta, store, zones, now):
    """Read errors are not swallowed: no spend data, no launch. "Yesterday" is counted in each account's own timezone."""
    out = {'yesterday': 0.0, 'booked': 0.0, 'waiting': [], 'recent': defaultdict(float)}

    def has_spent(adset_id):
        if sum(meta.lifetime_spend(adset_id).values()) > 0:
            store.mark_spent(adset_id)
            return True
        return False

    for acc, tz in zones.items():
        today = now.astimezone(ZoneInfo(tz)).date()
        y = (today - dt.timedelta(days=1)).isoformat()
        out['yesterday'] += meta.spend(acc, y)
        rows = store.kept(acc)
        known = {r['adset_id'] for r in rows if r['has_spent']}
        money, waiting = budget.booked(rows, meta.adsets(acc), meta.spend_by_adset(acc, y),
                                       lambda i, known=known: i in known or has_spent(i), config.minor_units(cfg))
        out['booked'] += money
        out['waiting'] += waiting
        since = (today - dt.timedelta(days=cfg['rules']['duplicate_days'])).isoformat()
        for camp, ad, spend in meta.spend_by_ad_name(acc, since, today.isoformat()):
            p = naming.parse_campaign(cfg, camp)
            if p:
                out['recent'][ad, f'{p["funnel"]}|{p["lang"]}'] += spend
    return out


def open_accounts(cfg, meta, store):
    """Accounts each cell may use now. -> ({cell: [account]}, {page_id: room}, notes)"""
    room, closed, notes, out = {}, set(), [], {}
    for a in sorted({x for c in cfg['cells'] for x in c['accounts']}):
        page = cfg['accounts'][a]['page_id']
        try:
            room[page] = meta.page_room(builder.account_id(cfg, a), str(page), cfg['limits']['page_ads_margin'])
        except MetaError as e:
            if e.kind:
                raise
            closed.add(a)
            notes.append(f'{a}: page room could not be read, skipped today ({e})')
    for c in cfg['cells']:
        cell, out[cell_key(c)] = cell_key(c), []
        for a in c['accounts']:
            last = None if a in closed else builder.current_campaign(cfg, meta, store, cell, a)
            if last and last['status'] not in ('ACTIVE', 'ARCHIVED'):
                notes.append(f'{cell} in {a}: campaign "{last["name"]}" is off, nothing added. Turn it on to resume')
            elif a not in closed:
                out[cell].append(a)
    return out, room, notes


def make_plan(cfg, meta, store, zones, now, day):
    rules, g = cfg['rules'], cfg['groups']
    creatives = catalog.load(cfg)
    notes = catalog.summary(cfg, creatives)[1]
    history, money = store.history(), read_money(cfg, meta, store, zones, now)
    seen = {}

    def look(attempt):
        adset_id = attempt['adset_id']
        if attempt['account_id'] not in zones:
            return {}
        if adset_id not in seen:
            try:
                spend = meta.lifetime_spend(adset_id)
                seen[adset_id] = {a['id']: (a['effective_status'], spend.get(a['id'], 0)) for a in meta.ads(adset_id)}
            except MetaError as e:
                if not e.gone:
                    raise
                seen[adset_id] = {}
        return seen[adset_id]

    skipped, ok = Counter(), defaultdict(list)
    for c in creatives:
        good, why = selection.eligible(c, history.get((c.key, c.cell), []), money['recent'], day, rules, look)
        if good:
            ok[c.cell].append(c)
        else:
            skipped[why] += 1

    accounts, room, more = open_accounts(cfg, meta, store)
    for r in money['waiting']:             # Meta does not count ads that are off, but you may turn them on
        page = cfg['accounts'].get(r['account'], {}).get('page_id')
        if room.get(page) is not None:
            room[page] = max(0, room[page] - len(store.ad_keys(r['name'])))
    composed = {}
    for cell, cands in ok.items():
        attempts = {c.key: sum(h['status'] == 'created' for h in history.get((c.key, cell), [])) for c in cands}
        refused = {c.key: h['ad_error'] for c in cands for h in history.get((c.key, cell), []) if h['ad_error']}
        if refused:
            key = sorted(refused)[0]
            notes.append(f'{cell}: {len(refused)} creatives broke an earlier launch and go last, e.g. {key}: {refused[key][:150]}')
        if accounts[cell]:
            def compose(some):
                return selection.compose(some, attempts, cfg['lanes'], g['size'], g['min_size'], g['explore_share'],
                                         f'{day}|{cell}')
            # one more try a day for the refused, among themselves: the cause may have been fixed
            composed[cell] = (compose([c for c in cands if c.key not in refused]) +
                              compose([c for c in cands if c.key in refused])[:1])
    today = store.made_on(day.isoformat())
    allowed = budget.groups_allowed(cfg, money['yesterday'], money['booked'], len(today))
    recent = Counter(r['cell'] for r in store.made_since((day - dt.timedelta(days=6)).isoformat()))
    capacity, no_room = {cell: len(x) for cell, x in composed.items()}, []
    while True:                            # a cell without room gives its slots to the others
        seats = selection.share_out(allowed['groups'], {cell_key(c): c['weight'] for c in cfg['cells']}, capacity, recent)
        placed, rest = placement.place(cfg, [x for cell, n in seats.items() for x in composed[cell][:n]],
                                       accounts, Counter(r['account'] for r in today), room)
        if not rest:
            break
        no_room += rest
        for cell in {x.cell for x, _ in rest}:
            capacity[cell] = sum(x.cell == cell for x in placed)
    return {'groups': placed, 'no_room': no_room, 'skipped': skipped, 'money': {**money, **allowed}, 'notes': notes + more}


def create(cfg, meta, store, groups, zones, now, day):
    done, failed, notes, stop, streak = [], [], [], '', 0
    for g in groups:
        acc = builder.account_id(cfg, g.account)
        name = naming.adset(cfg, day, g, store.next_seq(day.isoformat()))
        store.reserve(day.isoformat(), g, acc, name, cfg['launch']['adset_budget'])      # before writing to Meta
        start = builder.next_midnight(zones[acc], max(now, dt.datetime.now(dt.timezone.utc)))     # a run may cross midnight
        try:
            done.append((name, builder.build(cfg, meta, store, g, name, day, start)))
            streak = 0
            continue
        except Exception as e:
            log.exception('ad set %s was not created', name)
            failed.append((name, str(e)))
            streak += 1
            if isinstance(e, MetaError) and e.kind:
                stop = 'Meta rate limit' if e.kind == 'limit' else 'Meta access'
            elif streak >= cfg['limits']['fail_stop']:
                stop = f'{streak} errors in a row'
        row = store.row(name)
        try:
            notes.append(settle(meta, store, row))
        except Exception as e:
            state = 'MAY BE ON, check it in Ads Manager now' if row['status'] == 'activating' else 'is off'
            notes.append(f'{name}: unfinished ad set {state}. The next run will settle it ({e})')
        if stop:
            break
    return done, failed, stop, notes


def run(cfg, meta, store, live, now=None, send=notify.send):
    now = now or dt.datetime.now(dt.timezone.utc)
    day = now.astimezone(ZoneInfo(cfg['timezone'])).date()
    done, failed, stop, notes = [], [], '', []
    try:
        zones = read_accounts(cfg, meta)
        if live:
            notes = [try_settle(meta, store, r, zones) for r in store.open_rows()]
        plan = make_plan(cfg, meta, store, zones, now, day)
        if live:
            done, failed, stop, more = create(cfg, meta, store, plan['groups'], zones, now, day)
            notes += more
    except Exception as e:
        send('\n'.join([f'Autolaunch {day}: STOPPED. {e}'] + [f'  {n}' for n in notes]))
        raise
    text = notify.report(cfg, day, live, plan, done, failed, stop, notes)
    send(text)
    return {'plan': plan, 'done': done, 'failed': failed, 'stop': stop, 'text': text}
