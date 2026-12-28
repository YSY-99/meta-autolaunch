"""Offline checks: Meta is replaced by an in-memory fake."""
import datetime as dt
import shutil
from pathlib import Path

import pytest

from autolaunch import budget, builder, catalog, config, demo, naming, runner, selection
from autolaunch.meta_client import MetaClient, MetaError
from autolaunch.store import Store

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime(2030, 1, 15, 18, tzinfo=dt.timezone.utc)
CELL = 'funnel_a|en'
LIMIT = MetaError('x', {'code': 17, 'message': 'limit'})
REFUSED = MetaError('x', {'code': 100, 'message': 'bad'})


class Meta(demo.FakeMeta):
    """fail = {method: [error or None per call]}; the last entry repeats."""

    def __init__(self, **fail):
        super().__init__()
        for method, plan in fail.items():
            real, plan = getattr(self, method), list(plan)

            def call(*a, real=real, plan=plan, **k):
                e = plan.pop(0) if len(plan) > 1 else plan[0]
                if e:
                    raise e
                return real(*a, **k)
            setattr(self, method, call)


@pytest.fixture
def cfg(tmp_path):
    c = demo.example_config(tmp_path)
    folder = catalog.folder_of(c, CELL)
    folder.mkdir(parents=True)
    for i in range(8):
        (folder / f'concept{chr(97 + i)}_1.jpg').write_bytes(b'x%d' % i)
    return c


@pytest.fixture
def store():
    return Store(':memory:')


def go(cfg, meta, store, live=True, days=0, now=NOW):
    return runner.run(cfg, meta, store, live, now + dt.timedelta(days=days), send=lambda t: None)


def statuses(store):
    return [r['status'] for r in store.q('SELECT status FROM adsets ORDER BY rowid')]


def on(meta):
    return [s for s in meta.sets.values() if s['status'] == 'ACTIVE']


# --- config ---
def test_example_config_is_rejected_until_filled(tmp_path):
    for n in ('config', 'copy'):
        shutil.copy(ROOT / f'{n}.example.yaml', tmp_path / f'{n}.yaml')
    with pytest.raises(config.ConfigError, match='pixel_id'):
        config.load(tmp_path / 'config.yaml')


@pytest.mark.parametrize('change, text', [
    (lambda c: c['geo'].clear(), 'geo'),
    (lambda c: c['geo'][CELL].update(exclude=[False]), 'quoted'),
    (lambda c: c['geo'][CELL].update(exclude=['UK']), 'GB'),
    (lambda c: c['accounts']['account_1'].update(funnels=[]), 'not allowed'),
    (lambda c: c['accounts']['account_1'].update(account_id='act_1'), 'without act_'),
    (lambda c: c['accounts']['account_1'].update(weight=0), 'above zero'),
    (lambda c: c['launch'].update(bid_strategy='COST_CAP'), 'bid_amount'),
    (lambda c: c['launch'].update(objective='SALES'), 'OUTCOME_'),
    (lambda c: c['launch'].update(adset_budget='10$'), 'must be a number'),
    (lambda c: c['audience'].update(age_min=30), 'advantage_audience'),
    (lambda c: c['geo'].update({CELL: {'countries': ['US'], 'exclude': []}}), 'two lists'),
    (lambda c: c['geo'][CELL].update(include=None), 'two lists'),
    (lambda c: c['naming'].update(separator='_'), 'recognise'),
    (lambda c: c['naming'].update(separator='-'), 'recognise'),
    (lambda c: c['rules'].update(baned=['x']), 'spelling'),
    (lambda c: c['accounts']['account_1'].update(dsa={'beneficary': 'x'}), 'spelling'),
    (lambda c: c.pop('limits'), 'missing: limits'),
    (lambda c: c.pop('currency'), 'missing: currency'),
])
def test_bad_config(cfg, change, text):
    change(cfg)
    with pytest.raises(config.ConfigError, match=text):
        config.validate(cfg)


@pytest.mark.parametrize('text', [None, 'a:\n\tb: 1', ''])
def test_unreadable_config(tmp_path, text):
    if text is not None:
        (tmp_path / 'config.yaml').write_text(text)
    with pytest.raises(config.ConfigError):
        config.load(tmp_path / 'config.yaml')


def test_account_currency_must_match(cfg, store):
    meta = Meta()
    meta.currency = 'EUR'
    with pytest.raises(config.ConfigError, match='EUR'):
        go(cfg, meta, store)


def test_currency_without_cents(cfg):
    g = selection.Group(CELL, 'new', 'image', 'score', [], 'account_1')
    assert builder.adset_payload(cfg, g, 'n', '1', None)['daily_budget'] == 1000
    cfg['currency'] = 'JPY'
    assert builder.adset_payload(cfg, g, 'n', '1', None)['daily_budget'] == 10


# --- creation ---
def test_dry_writes_nothing(cfg, store):
    meta = Meta()
    assert len(go(cfg, meta, store, live=False)['plan']['groups']) == 2
    assert not meta.camps and not store.history()


def test_paused_mode_creates_ad_sets_off_and_second_run_adds_nothing(cfg, store):
    meta = Meta()
    assert len(go(cfg, meta, store)['done']) == 2
    assert len(meta.camps) == 1 and len(meta.sets) == 2 and len(meta.ad) == 8 and not on(meta)
    assert all('publisher_platforms' not in s['targeting'] for s in meta.sets.values())
    assert not go(cfg, meta, store)['done'] and len(meta.sets) == 2


def test_active_mode_turns_on_after_checks(cfg, store):
    cfg['launch']['status'] = 'ACTIVE'
    meta = Meta()
    go(cfg, meta, store)
    assert len(on(meta)) == 2 and statuses(store) == ['created', 'created']


@pytest.mark.parametrize('error', [LIMIT, REFUSED])
def test_partial_ad_set_never_spends_and_creatives_return(cfg, store, error):
    cfg['launch']['status'] = 'ACTIVE'
    meta = Meta(create_ad=[None, None, None, error])
    res = go(cfg, meta, store)
    assert not on(meta) and set(statuses(store)) == {'failed'}
    assert bool(res['stop']) == (error is LIMIT)
    assert all(s['name'].startswith('FAILED ') for s in meta.sets.values())
    # the creative that Meta refused waits at the back, so only one full ad set is left
    assert len(go(cfg, Meta(), store)['done']) == (2 if error is LIMIT else 1)


def test_everything_down_after_creation_is_settled_next_run(cfg, store):
    cfg['launch']['status'] = 'ACTIVE'
    meta = Meta(create_ad=[None, LIMIT], adset=[LIMIT], ads=[LIMIT], update=[LIMIT])
    assert go(cfg, meta, store)['stop']
    assert statuses(store) == ['reserved'] and not on(meta)
    calm = demo.FakeMeta()
    calm.camps, calm.sets, calm.ad, calm.n = meta.camps, meta.sets, meta.ad, meta.n
    assert len(go(cfg, calm, store)['done']) == 2 and statuses(store) == ['failed', 'created', 'created']


def test_unclear_activation_is_reported_loudly(cfg, store):
    cfg['launch']['status'] = 'ACTIVE'
    meta = Meta(update=[LIMIT], adset=[None, LIMIT])
    assert 'MAY BE ON' in go(cfg, meta, store)['text'] and statuses(store) == ['activating']


def test_crash_then_human_turns_it_on_is_respected(cfg, store):
    meta = Meta()
    go(cfg, meta, store)
    store.write("UPDATE adsets SET status = 'reserved'")
    for s in meta.sets.values():
        s['status'] = 'ACTIVE'
    cfg['launch']['adset_budget'] = 20
    go(cfg, meta, store)
    assert len(on(meta)) == 2 and statuses(store) == ['created', 'created']


def test_account_renamed_in_config_does_not_break_settling(cfg, store):
    meta = Meta()
    go(cfg, meta, store)
    store.write("UPDATE adsets SET status = 'reserved', account = 'old_name'")
    go(cfg, meta, store)
    assert statuses(store) == ['created', 'created']


def test_wrong_pixel_is_rejected(cfg, store):
    class Bad(Meta):
        def create_adset(self, acc, p):
            i = super().create_adset(acc, p)
            self.sets[i]['promoted_object']['pixel_id'] = '999'
            return i
    cfg['launch']['status'] = 'ACTIVE'
    meta = Bad()
    assert not go(cfg, meta, store)['done'] and not on(meta) and set(statuses(store)) == {'failed'}


@pytest.mark.parametrize('field, value', [('targeting', {'geo_locations': {'countries': ['US']}}),
                                          ('start_time', '2030-01-15T00:00:00+0000'), ('bid_strategy', 'COST_CAP')])
def test_other_wrong_fields_are_rejected(cfg, store, field, value):
    class Bad(Meta):
        def create_adset(self, acc, p):
            return super().create_adset(acc, {**p, field: value})
    cfg['launch']['status'] = 'ACTIVE'
    meta = Bad()
    assert not go(cfg, meta, store)['done'] and not on(meta)


@pytest.mark.parametrize('state', ['DELETED', 'ARCHIVED'])
def test_unfinished_ad_set_removed_by_human_frees_the_queue(cfg, store, state):
    meta = Meta()
    go(cfg, meta, store)
    store.write("UPDATE adsets SET status = 'reserved'")
    for s in meta.sets.values():
        s['status'] = state
    meta.update = None                     # Meta refuses to change removed objects
    assert len(go(cfg, meta, store)['done']) == 2 and statuses(store)[:2] == ['failed', 'failed']


def test_unfinished_row_of_a_dropped_account_is_held_not_fatal(cfg, store):
    meta = Meta()
    go(cfg, meta, store)
    store.write("UPDATE adsets SET status = 'reserved', account_id = '777'")
    res = go(cfg, meta, store)
    assert not res['done'] and not res['stop'] and 'no longer in the config' in res['text']


def test_not_found_is_not_proof_of_deletion(cfg, store):
    meta = Meta()
    go(cfg, meta, store)
    store.write("UPDATE adsets SET status = 'reserved'")

    def missing(i):
        raise MetaError('x', {'code': 100, 'error_subcode': 33, 'message': 'no object'})
    meta.adset = missing
    assert 'outcome unknown' in go(cfg, meta, store)['text'] and statuses(store) == ['reserved'] * 2


def test_settling_restores_a_lost_ad_id(cfg, store):
    meta = Meta()
    go(cfg, meta, store)
    store.write("UPDATE adsets SET status = 'reserved'")
    store.write('UPDATE ads SET ad_id = NULL')
    go(cfg, meta, store)
    assert not store.q('SELECT * FROM ads WHERE ad_id IS NULL')


def test_one_bad_creative_does_not_block_the_queue(cfg, store):
    class Picky(Meta):
        def create_ad(self, acc, sid, name, creative):
            if name == 'concepta_1':
                raise REFUSED
            return super().create_ad(acc, sid, name, creative)
    cfg['accounts']['account_1']['groups_per_day'] = 1
    meta = Picky()
    assert go(cfg, meta, store)['failed']
    res = go(cfg, meta, store, days=1)
    assert res['done'] and 'broke an earlier launch' in res['text']


# --- campaigns ---
def test_archived_campaign_opens_the_next_part(cfg, store):
    meta = Meta()
    go(cfg, meta, store)
    next(iter(meta.camps.values()))['status'] = 'ARCHIVED'
    store.write('DELETE FROM ads')
    store.write('DELETE FROM adsets')
    assert len(go(cfg, meta, store)['done']) == 2
    assert [naming.parse_campaign(cfg, c['name'])['part'] for c in meta.camps.values()] == [1, 2]


def two_cells(cfg):
    cfg['languages']['de'] = {'locales': []}
    cfg['geo']['funnel_a|de'] = {'include': ['DE'], 'exclude': []}
    cfg['copy']['funnel_a|de'] = cfg['copy'][CELL]
    cfg['cells'].append({'funnel': 'funnel_a', 'lang': 'de', 'weight': 1, 'accounts': ['account_1']})
    folder = catalog.folder_of(cfg, 'funnel_a|de')
    folder.mkdir(parents=True)
    for i in range(8):
        (folder / f'konzept{chr(97 + i)}_1.jpg').write_bytes(b'd%d' % i)


def test_cells_take_turns_with_one_slot_a_day(cfg, store):
    two_cells(cfg)
    cfg['limits']['groups_per_day'] = 1
    meta = Meta()
    cells = [go(cfg, meta, store, days=d)['plan']['groups'][0].cell for d in range(2)]
    assert set(cells) == {CELL, 'funnel_a|de'}


def test_cell_without_room_gives_its_slot_away(cfg, store):
    two_cells(cfg)
    cfg['limits']['groups_per_day'] = 1
    cfg['accounts']['full'] = {**cfg['accounts']['account_1'], 'page_id': '2'}
    cfg['cells'][1]['accounts'] = ['full']
    meta = Meta()
    meta.page_room = lambda acc, page, margin: 0 if page == '2' else 100
    res = go(cfg, meta, store)
    assert [g.cell for g in res['plan']['groups']] == [CELL] and 'not placed funnel_a|de' in res['text']


def test_waiting_ads_reserve_page_room(cfg, store):
    meta = Meta()
    meta.page_room = lambda acc, page, margin: 10
    go(cfg, meta, store)
    for i in range(8):
        (catalog.folder_of(cfg, CELL) / f'later{chr(97 + i)}_1.jpg').write_bytes(b'l%d' % i)
    assert not go(cfg, meta, store, days=1)['done']



def test_new_campaign_not_yet_visible_is_not_duplicated(cfg, store):
    meta = Meta()
    meta.lag = True
    go(cfg, meta, store)
    assert len(meta.camps) == 1


@pytest.mark.parametrize('full', [False, True])
def test_campaign_paused_by_human_is_left_alone(cfg, store, full):
    meta = Meta()
    go(cfg, meta, store)
    next(iter(meta.camps.values()))['status'] = 'PAUSED'
    if full:
        cfg['limits']['adsets_per_campaign'] = 1
    store.write('DELETE FROM ads')
    store.write('DELETE FROM adsets')
    res = go(cfg, meta, store)
    assert not res['done'] and not res['failed'] and len(meta.camps) == 1 and 'is off, nothing added' in res['text']


def test_full_campaign_opens_next_part(cfg, store):
    cfg['limits']['adsets_per_campaign'] = 1
    meta = Meta()
    go(cfg, meta, store)
    parsed = [naming.parse_campaign(cfg, c['name']) for c in meta.camps.values()]
    assert [(p['num'], p['part']) for p in parsed] == [(1, 1), (2, 2)]


def test_foreign_campaign_names(cfg):
    assert naming.campaign_number(cfg, 'XX-7 made by hand') == 7
    assert naming.parse_campaign(cfg, 'XX-7 made by hand') is None
    assert naming.parse_campaign(cfg, None) is None


# --- money ---
def test_spend_error_means_no_launch(cfg, store):
    meta = Meta(spend=[MetaError('x', {'code': 1, 'message': 'x'})])
    with pytest.raises(MetaError):
        go(cfg, meta, store)
    assert not meta.sets


def test_groups_allowed(cfg):
    for spent, booked, made, want in [(0, 0, 0, 4), (70, 10, 0, 2), (500, 0, 0, 0), (0, 0, 4, 0)]:
        assert budget.groups_allowed(cfg, spent, booked, made)['groups'] == want


def test_booked_money():
    def row(i, status='created'):
        return {'adset_id': i, 'status': status, 'budget': 10}
    live = {'on': {'effective_status': 'ACTIVE', 'daily_budget': '3000'},
            'done': {'effective_status': 'PAUSED', 'daily_budget': '1000'},
            'wait': {'effective_status': 'PAUSED', 'daily_budget': '1000'}}
    rows = [row('on'), row('done'), row('wait'), row('archived'), row('lost', 'reserved')]
    assert budget.booked(rows, live, {'on': 12}, lambda i: i == 'done', 100) == (18 + 10 + 10, [row('wait')])


@pytest.mark.parametrize('tz, hour', [('UTC', 18), ('Asia/Tokyo', 18), ('America/Los_Angeles', 5), ('Pacific/Kiritimati', 12)])
@pytest.mark.parametrize('delay', [0, 2])
@pytest.mark.parametrize('status', ['ACTIVE', 'PAUSED'])
def test_budgets_never_exceed_the_cap(cfg, store, tz, hour, delay, status):
    """Two weeks of daily runs with full delivery, starting `delay` days late."""
    cfg['launch']['status'] = status
    folder = catalog.folder_of(cfg, CELL)
    for i in range(200):
        (folder / f'more{i}x_1.jpg').write_bytes(b'm%d' % i)
    cfg['accounts']['account_1']['groups_per_day'] = 4
    meta = Meta()
    meta.tz = tz
    start = NOW.replace(hour=hour)
    for d in range(14):
        now = start + dt.timedelta(days=d)
        y = (now.astimezone(builder.ZoneInfo(tz)).date() - dt.timedelta(days=1)).isoformat()
        meta.by_adset = {i: 10.0 for i, s in meta.sets.items() if s['status'] == 'ACTIVE'
                         and (dt.date.fromisoformat(s['start_time'][:10]) + dt.timedelta(days=delay)).isoformat() <= y}
        meta.yesterday = sum(meta.by_adset.values())
        go(cfg, meta, store, now=now)
        assert len(meta.sets) * 10 <= 100
    assert len(meta.sets) == 10


# --- selection ---
def test_eligibility(cfg):
    c, day = catalog.Creative('a_1', CELL, 'image', {}, 'a'), NOW.date()

    def row(days, status='created'):
        return {'status': status, 'adset_id': 's', 'ad_id': 'a', 'day': (day - dt.timedelta(days=days)).isoformat()}

    def why(h, state=None, recent=None):
        def look(i):
            assert state is not None, 'asked Meta without need'
            return {'a': state} if state else {}
        return selection.eligible(c, h, recent or {}, day, cfg['rules'], look)
    assert why([])[0] and why([row(1, 'failed')])[0]
    assert why([row(9)], ('PAUSED', 1))[0]
    assert why([row(2)])[1] == 'too early to judge'
    assert why([row(9)], ('ACTIVE', 1))[1] == 'still on'
    assert why([row(9)], ('ACTIVE', 50))[1] == 'already tested'
    assert why([row(9)], ('PAUSED', 0))[1] == 'waiting to be turned on'
    assert why([row(9)], ('CAMPAIGN_PAUSED', 1))[1] == 'campaign paused'
    assert why([row(9)], ('DISAPPROVED', 0))[1] == 'rejected by Meta'
    assert why([row(9)], ())[1] == 'old ad not found in Meta'
    assert why([row(30), row(9)])[1] == 'no attempts left'
    assert why([row(9, 'reserved')])[1] == 'last launch not settled'
    assert why([], None, {('a_1', CELL): 10})[1] == 'already running'


def test_no_relaunch_while_first_is_waiting_or_on_then_one_retry(cfg, store):
    meta = Meta()
    go(cfg, meta, store)
    assert not go(cfg, meta, store, days=6)['done']
    for s in meta.sets.values():
        s['status'] = 'ACTIVE'
    meta.lifetime = {a['name']: 1.0 for a in meta.ad.values()}
    assert not go(cfg, meta, store, days=7)['done']
    for s in meta.sets.values():
        s['status'] = 'PAUSED'
    assert len(go(cfg, meta, store, days=8)['done']) == 2
    for s in meta.sets.values():
        s['status'] = 'PAUSED'
    assert not go(cfg, meta, store, days=30)['done']


def test_groups_do_not_mix(cfg):
    cs = [catalog.Creative(f'c{i}_{v}{m}', CELL, m, {}, f'c{i}', i, lane)
          for i in range(9) for v in (1, 2) for m, lane in (('image', 'new'), ('video', 'backlog'))]
    groups = selection.compose(cs, {}, cfg['lanes'], 4, 3, 0.3, 'seed')
    assert groups == selection.compose(cs, {}, cfg['lanes'], 4, 3, 0.3, 'seed')
    for g in groups:
        assert len({c.concept for c in g.items}) == len(g.items) >= 3
        assert {(c.lane, c.media) for c in g.items} == {(g.lane, g.media)}
    used = [c.key for g in groups for c in g.items]
    assert len(used) == len(set(used))
    assert [g.lane for g in groups] == sorted((g.lane for g in groups), key=cfg['lanes'].index)


def test_share_out():
    assert selection.share_out(4, {'a': 3, 'b': 1}, {'a': 9, 'b': 9}) == {'a': 3, 'b': 1}
    assert selection.share_out(4, {'a': 3, 'b': 1}, {'a': 1, 'b': 9}) == {'a': 1, 'b': 3}


# --- files ---
def test_concept_ignores_size_and_variant():
    for name in ('promo_1_1200x628', 'promo_2_1080x1920', 'promo_3', 'promo_4_777x333', 'Promo-5'):
        assert catalog.concept_of(name) == 'promo'


def test_sizes_become_one_ad(cfg):
    folder = catalog.folder_of(cfg, CELL)
    for s in ('1080x1350', '1080x1920', '1200x628'):
        (folder / f'multi_1_{s}.png').write_bytes(s.encode())
        (folder / f'clip_1_{s}.mp4').write_bytes(s.encode())
    found = catalog.load(cfg)
    c = next(c for c in found if c.key == 'multi_1')
    assert set(c.files) == {'portrait', 'story', 'wide'}
    assert {x.concept for x in found if x.media == 'video'} == {'clip'}
    g = selection.Group(CELL, 'new', 'image', 'score', [c], 'account_1')
    spec = builder.creative_spec(cfg, g, c, dict.fromkeys(c.files, 'h'))
    assert len(spec['asset_feed_spec']['asset_customization_rules']) == 3


@pytest.mark.parametrize('shapes, order', [
    (['portrait', 'story'], ['story', 'portrait']), (['square', 'portrait'], ['portrait', 'square']),
    (['story', 'wide'], ['story', 'wide'])])
def test_size_rules_end_with_a_catch_all(shapes, order):
    rules = builder.size_rules(shapes)
    assert [r['image_label']['name'] for r in rules] == order
    assert [not r['customization_spec'] for r in rules] == [False, True]


def test_scores_from_excel_and_clear_errors(cfg):
    p = Path(cfg['paths']['scores'])
    p.write_text('key;funnel;lang;score;lane\nconcepta_1.jpg;funnel_a;en;0,9;backlog\ngone_1;funnel_a;en;1;\n', encoding='utf-8-sig')
    found = catalog.load(cfg)
    assert [(c.score, c.lane) for c in found if c.key == 'concepta_1'] == [(0.9, 'backlog')]
    assert 'gone_1' in catalog.summary(cfg, found)[1][0]
    for bad, text in [('a,funnel_a,en,1,nwe', 'unknown lane'), ('a,funnel_a,en,high,new', 'not a number')]:
        p.write_text('key,funnel,lang,score,lane\n' + bad)
        with pytest.raises(config.ConfigError, match=text):
            catalog.load(cfg)


def test_missing_folder_is_reported(cfg, store):
    shutil.rmtree(catalog.folder_of(cfg, CELL))
    assert 'folder not found' in go(cfg, Meta(), store)['text']


def test_warns_when_eu_has_no_dsa(cfg):
    assert 'EU' in config.warnings(cfg)[0]
    cfg['geo'][CELL]['include'] = ['US']
    assert not config.warnings(cfg)


# --- the rest ---
def test_next_midnight():
    now = dt.datetime(2030, 1, 15, 3, tzinfo=dt.timezone.utc)
    assert builder.next_midnight('America/New_York', now) == '2030-01-15T00:00:00-0500'
    assert builder.next_midnight('UTC', now) == '2030-01-16T00:00:00+0000'


def test_any_crash_is_reported(cfg, store):
    sent = []
    with pytest.raises(KeyError):
        runner.run(cfg, Meta(account=[KeyError('x')]), store, True, NOW, send=sent.append)
    assert 'STOPPED' in sent[0]


def test_client_retries_reads_but_never_writes(monkeypatch):
    calls = []

    class R:
        status_code = 503
        def json(self): return {'error': {'code': 2, 'message': 'later'}}
    m = MetaClient('t', 'v1', waits=(0, 0))
    monkeypatch.setattr(m.http, 'request', lambda *a, **k: calls.append(a) or R())
    with pytest.raises(MetaError):
        m.get('x')
    assert len(calls) == 3
    with pytest.raises(MetaError):
        m.post('x', name='n')
    assert len(calls) == 4


def test_client_requests(monkeypatch):
    calls, m = [], MetaClient('secret', 'v1')

    class R:
        status_code = 200
        def __init__(self, j): self.j = j
        def json(self): return self.j

    def request(method, url, **k):
        calls.append((method, url, k))
        after = k.get('params', {}).get('after')
        if url.endswith('/ads_volume'):
            return R({'data': [{'actor_id': '5', 'ads_running_or_in_review_count': 240, 'limit_on_ads_running_or_in_review': 250}]})
        if method == 'POST':
            return R({'id': '9'})
        return R({'data': [{'id': after or '1', 'effective_status': 'ACTIVE'}],
                  'paging': {} if after else {'next': 'x', 'cursors': {'after': '2'}}})
    monkeypatch.setattr(m.http, 'request', request)
    assert set(m.adsets('7')) == {'1', '2'}
    assert calls[0][1].endswith('/v1/act_7/adsets') and calls[0][2]['params']['effective_status'].startswith('["ACTIVE"')
    assert m.page_room('7', '5', 5) == 5
    m.create_adset('7', {'name': 'n', 'targeting': {'age_min': 18}, 'x': None})
    assert calls[-1][2]['data'] == {'name': 'n', 'targeting': '{"age_min": 18}'}
    assert 'secret' not in str(calls)


def test_large_video_goes_in_chunks_and_small_in_one_request(tmp_path, monkeypatch):
    from autolaunch import meta_client
    video, m, got, phases = tmp_path / 'v.mp4', MetaClient('t', 'v1'), {}, []
    video.write_bytes(b'0123456789')

    class R:
        status_code = 200
        def __init__(self, j): self.j = j
        def json(self): return self.j

    def request(method, url, data=None, files=None, **k):
        if method == 'GET':
            return R({'status': {'video_status': 'ready'}})
        phase = data.get('upload_phase', 'whole')
        phases.append(phase)
        if phase == 'whole':
            return R({'id': '8'})
        if phase == 'start':
            return R({'video_id': '9', 'upload_session_id': 's', 'start_offset': '0', 'end_offset': '4'})
        if phase == 'transfer':
            at = int(data['start_offset'])
            got[at] = files['video_file_chunk'][1]
            nxt = at + len(got[at])
            return R({'start_offset': str(nxt), 'end_offset': str(min(nxt + 4, 10))})
        return R({'success': True})
    monkeypatch.setattr(m.http, 'request', request)
    assert m.upload_video('1', video) == '8' and phases == ['whole']
    monkeypatch.setattr(meta_client, 'CHUNK_FROM', 5)
    phases.clear()
    assert m.upload_video('1', video) == '9'
    assert phases == ['start', 'transfer', 'transfer', 'transfer', 'finish']
    assert b''.join(got[k] for k in sorted(got)) == b'0123456789'


def test_demo_runs_without_meta(tmp_path, capsys):
    demo.main(tmp_path)
    out = capsys.readouterr().out
    assert out.count('created ad sets') == 2 and 'Limited by: spend cap' in out and 'failed' not in out
