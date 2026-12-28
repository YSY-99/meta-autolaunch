"""`python -m autolaunch demo`: two days of launches against an in-memory Meta. No token, no config, no spend."""
import copy
import datetime as dt
from pathlib import Path

from . import config, runner
from .store import Store

ROOT = Path(__file__).resolve().parents[1]


class FakeMeta:
    """Keeps objects in memory. Tests use it too: set the attributes to simulate spend and failures."""

    def __init__(self):
        self.camps, self.sets, self.ad, self.n = {}, {}, {}, 0
        self.tz, self.currency, self.yesterday, self.recent, self.lag = 'UTC', 'USD', 0.0, [], False
        self.by_adset, self.lifetime = {}, {}

    def id(self):
        self.n += 1
        return str(self.n)

    def account(self, acc): return {'timezone_name': self.tz, 'currency': self.currency}
    def campaigns(self, acc, contains):
        return [] if self.lag else [c for c in self.camps.values() if contains in c['name']]
    def count_adsets(self, cid): return sum(s['campaign_id'] == cid for s in self.sets.values())
    def adsets(self, acc): return {i: {**s, 'effective_status': s['status']} for i, s in self.sets.items()}
    def adset(self, sid): return dict(self.sets[sid])
    def ads(self, sid):
        if self.sets[sid]['status'] in ('ARCHIVED', 'DELETED'):
            return []
        off = {'PAUSED': 'ADSET_PAUSED'}.get(self.sets[sid]['status'], 'ACTIVE')
        return [{'effective_status': off, **a} for a in self.ad.values() if a['adset_id'] == sid]
    def page_room(self, acc, page, margin): return 100
    def spend(self, acc, day): return self.yesterday
    def spend_by_adset(self, acc, day): return self.by_adset
    def spend_by_ad_name(self, acc, since, until): return self.recent
    def lifetime_spend(self, sid): return {a['id']: self.lifetime.get(a['name'], 0.0) for a in self.ads(sid)}
    def upload_image(self, acc, path): return 'hash' + self.id()
    def update(self, sid, **fields): self.sets[sid].update(fields)

    def create_campaign(self, acc, name, cfg):
        i = self.id()
        self.camps[i] = {'id': i, 'name': name, 'status': 'ACTIVE'}
        return i

    def create_adset(self, acc, p):
        i = self.id()
        self.sets[i] = {'id': i, **copy.deepcopy(p)}
        return i

    def create_ad(self, acc, sid, name, creative):
        i = self.id()
        self.ad[i] = {'id': i, 'name': name, 'adset_id': sid, 'creative': creative}
        return i


def example_config(folder):
    """The example files with placeholders filled in."""
    for n in ('config', 'copy'):
        text = (ROOT / f'{n}.example.yaml').read_text(encoding='utf-8')
        (Path(folder) / f'{n}.yaml').write_text(text.replace('REPLACE_ME', '1'), encoding='utf-8')
    return config.load(Path(folder) / 'config.yaml')


def main(folder):
    cfg = example_config(folder)
    cfg['accounts']['account_1']['groups_per_day'] = cfg['limits']['groups_per_day']
    creatives = Path(cfg['paths']['creatives']) / 'funnel_a' / 'en'
    creatives.mkdir(parents=True)

    def add(*concepts):
        for concept in concepts:
            for v in (1, 2, 3):
                (creatives / f'{concept}_{v}.jpg').write_bytes(f'{concept}{v}'.encode())

    meta, store = FakeMeta(), Store(cfg['paths']['db'])
    now = dt.datetime.now(dt.timezone.utc)
    try:
        print('DAY 1. Files arrived, the account is quiet.\n')
        add('before-after', 'founder', 'review', 'unboxing', 'myth')
        runner.run(cfg, meta, store, live=True, now=now - dt.timedelta(days=1))
        print('\nDAY 2. You turned those ad sets on, other campaigns spent 45, more files arrived.\n')
        for s in meta.sets.values():
            s['status'] = 'ACTIVE'
        meta.yesterday = 45.0
        add('price', 'story', 'how-it-works', 'gift')
        runner.run(cfg, meta, store, live=True, now=now)
        print('\nIN THE FAKE ACCOUNT\n')
        for c in meta.camps.values():
            print(c['name'])
            for s in meta.sets.values():
                print(f'  {s["name"]}: {len(meta.ads(s["id"]))} ads, {s["status"]}')
    finally:
        store.db.close()
