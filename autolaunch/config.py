"""Loads and validates the config. Any gap is an explicit error before the first write to Meta."""
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from . import naming

CAPPED = ('COST_CAP', 'LOWEST_COST_WITH_BID_CAP')
STRATEGIES = ('LOWEST_COST_WITHOUT_CAP',) + CAPPED
# Meta takes budgets in whole units for these currencies and in cents for the rest.
NO_CENTS = {'CLP', 'COP', 'CRC', 'HUF', 'IDR', 'ISK', 'JPY', 'KRW', 'PYG', 'TWD', 'VND'}
NUM = (int, float)
REQUIRED = {
    'mode': str, 'timezone': str, 'currency': str, 'meta.api_version': str, 'meta.token_env': str,
    'paths.creatives': str, 'paths.scores': str, 'paths.copy': str, 'paths.db': str, 'paths.work': str,
    'launch.status': str, 'launch.objective': str, 'launch.optimization_goal': str, 'launch.billing_event': str,
    'launch.bid_strategy': str, 'launch.adset_budget': NUM, 'launch.call_to_action': str,
    'launch.special_ad_categories': list, 'launch.url_tags': str,
    'audience.age_min': int, 'audience.age_max': int, 'audience.advantage_audience': bool,
    'naming.prefix': str, 'naming.separator': str, 'naming.marker': str,
    'groups.size': int, 'groups.min_size': int, 'groups.explore_share': NUM, 'lanes': list,
    'rules.max_attempts': int, 'rules.retry_after_days': int, 'rules.retry_below': NUM,
    'rules.duplicate_days': int, 'rules.duplicate_spend': NUM, 'rules.banned': list,
    'limits.groups_per_day': int, 'limits.daily_spend_cap': NUM, 'limits.adsets_per_campaign': int,
    'limits.page_ads_margin': int, 'limits.fail_stop': int,
    'funnels': dict, 'languages': dict, 'geo': dict, 'accounts': dict, 'cells': list,
}

OPTIONAL = {'launch.bid_amount', 'launch.special_ad_category_countries'}
ACCOUNT_KEYS = {'account_id', 'page_id', 'instagram_id', 'funnels', 'groups_per_day', 'weight', 'attribution',
                'excluded_audiences', 'dsa'}
EU = set('AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE'.split())


class ConfigError(ValueError):
    pass


def read_yaml(path):
    try:
        data = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise ConfigError(f'file not found: {path}')
    except yaml.YAMLError as e:
        raise ConfigError(f'{Path(path).name} is not valid YAML (use spaces, not tabs): {e}')
    if not isinstance(data, dict):
        raise ConfigError(f'{Path(path).name} is empty or not a set of "key: value" lines')
    return data


def load(path):
    path = Path(path).resolve()
    cfg = read_yaml(path)
    if cfg.get('mode') is False:              # YAML reads a bare off as false
        cfg['mode'] = 'off'
    _check_shape(cfg)
    for k, v in cfg['paths'].items():
        cfg['paths'][k] = str((path.parent / v).resolve())
    cfg['copy'] = read_yaml(cfg['paths']['copy'])
    validate(cfg)
    return cfg


def _stop_if(bad):
    if bad:
        raise ConfigError('Config is not ready:\n  - ' + '\n  - '.join(bad))


def _is(value, kind):
    return isinstance(value, kind) and (kind is bool or not isinstance(value, bool))


def _check_shape(cfg):
    bad = []
    for path, kind in REQUIRED.items():
        node = cfg
        for part in path.split('.'):
            node = node.get(part) if isinstance(node, dict) else None
        if node is None:
            bad.append(f'missing: {path}')
        elif not _is(node, kind):
            want = {NUM: 'a number', int: 'a whole number', str: 'text', list: 'a [list]', dict: 'a block',
                    bool: 'true or false'}[kind]
            bad.append(f'{path}: {node!r} must be {want}')
    for block in {p.split('.')[0] for p in REQUIRED if '.' in p}:
        for k in cfg[block] if isinstance(cfg.get(block), dict) else []:
            if f'{block}.{k}' not in OPTIONAL and f'{block}.{k}' not in REQUIRED:
                bad.append(f'{block}.{k}: unknown setting, check the spelling')
    _stop_if(bad)


def _placeholders(node, path=''):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _placeholders(v, f'{path}.{k}' if path else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _placeholders(v, f'{path}[{i}]')
    elif isinstance(node, str) and 'REPLACE_ME' in node:
        yield path


def validate(cfg):
    _check_shape(cfg)
    bad = [f'not filled in: {p}' for p in _placeholders(cfg)]

    def need(ok, text):
        if not ok:
            bad.append(text)

    need(cfg['mode'] in ('off', 'dry', 'live'), 'mode: must be off, dry or live')
    try:
        ZoneInfo(cfg['timezone'])
    except Exception:
        bad.append(f'timezone: unknown zone {cfg["timezone"]}, use a name like Europe/Berlin')
    need(re.fullmatch('[A-Z]{3}', cfg['currency']), 'currency: must be a code like USD')

    la, g, r, lim, au = cfg['launch'], cfg['groups'], cfg['rules'], cfg['limits'], cfg['audience']
    need(la['status'] in ('PAUSED', 'ACTIVE'), 'launch.status: must be PAUSED or ACTIVE')
    need(la['objective'].startswith('OUTCOME_'), 'launch.objective: must look like OUTCOME_SALES or OUTCOME_LEADS')
    need(la['bid_strategy'] in STRATEGIES, f'launch.bid_strategy: must be one of {", ".join(STRATEGIES)}')
    if la['bid_strategy'] in CAPPED:
        need(_is(la.get('bid_amount'), NUM) and la['bid_amount'] > 0,
             f'launch.bid_amount: a number above zero is required for {la["bid_strategy"]}')
    need(la['adset_budget'] > 0, 'launch.adset_budget: must be above zero')
    if au['advantage_audience']:
        need(18 <= au['age_min'] <= 25 and au['age_max'] == 65,
             'audience: with advantage_audience Meta accepts only age_min 18-25 and age_max 65; '
             'set advantage_audience: false for other ages')
    else:
        need(13 <= au['age_min'] <= au['age_max'] <= 65, 'audience: ages must be between 13 and 65')
    need(1 <= g['min_size'] <= g['size'], 'groups: min_size must be between 1 and size')
    need(0 <= g['explore_share'] <= 1, 'groups.explore_share: must be between 0 and 1')
    need(cfg['lanes'], 'lanes: at least one is required')
    need(r['max_attempts'] >= 1, 'rules.max_attempts: must be at least 1')
    need(r['duplicate_days'] >= 1 and r['duplicate_spend'] > 0, 'rules: duplicate_days and duplicate_spend must be above zero')
    need(lim['fail_stop'] >= 1 and lim['adsets_per_campaign'] >= 1, 'limits: fail_stop and adsets_per_campaign must be at least 1')
    need(re.fullmatch('[A-Za-z0-9]+', cfg['naming']['prefix']), 'naming.prefix: letters and digits only')
    need(re.fullmatch('[A-Za-z0-9]+', cfg['naming']['marker']), 'naming.marker: letters and digits only')
    need(cfg['naming']['separator'].strip(), 'naming.separator: must contain a visible character')

    for name, f in cfg['funnels'].items():
        need(isinstance(f, dict) and f.get('promoted_object'), f'funnels.{name}: promoted_object is missing')
    for name, a in cfg['accounts'].items():
        if not isinstance(a, dict):
            bad.append(f'accounts.{name}: must be a block')
            continue
        for k in list(a.keys() - ACCOUNT_KEYS) + [f'dsa.{k}' for k in (a.get('dsa') or {}).keys() - {'beneficiary', 'payor'}]:
            bad.append(f'accounts.{name}.{k}: unknown setting, check the spelling')
        for f in ('account_id', 'page_id', 'funnels', 'attribution'):
            need(a.get(f), f'accounts.{name}: {f} is missing')
        need(re.fullmatch(r'\d+|.*REPLACE_ME.*', str(a.get('account_id'))),
             f'accounts.{name}.account_id: digits only, without act_')
        need(_is(a.get('weight'), NUM) and a['weight'] > 0, f'accounts.{name}.weight: must be a number above zero')
        need(_is(a.get('groups_per_day'), int), f'accounts.{name}.groups_per_day: must be a whole number')

    seen = set()
    for c in cfg['cells']:
        if not isinstance(c, dict) or not c.get('funnel') or 'lang' not in c or not c.get('accounts'):
            bad.append(f'cells: {c!r} needs funnel, lang and accounts')
            continue
        if isinstance(c['lang'], bool):
            bad.append('cells: put the language in quotes: "no"')
            continue
        key = cell_key(c)
        need(key not in seen, f'cells: {key} is listed twice')
        seen.add(key)
        need(re.fullmatch(r'[a-z0-9_]+\|[a-z0-9]+', key), f'cells: {key} - lowercase letters, digits and _ only')
        sample = naming.parse_campaign(cfg, naming.campaign(cfg, 12, '2030-01-15', c['funnel'], c['lang'], 3))
        need(sample == {'num': 12, 'funnel': c['funnel'], 'lang': c['lang'], 'part': 3},
             f'naming: the robot would not recognise its own campaigns for {key}. Use a separator like " / "')
        need(_is(c.get('weight'), NUM) and c['weight'] > 0, f'cells: {key} - weight must be a number above zero')
        need(c['funnel'] in cfg['funnels'], f'funnels: missing {c["funnel"]}')
        need(c['lang'] in cfg['languages'], f'languages: missing {c["lang"]}')
        if key not in cfg['geo']:
            bad.append(f'geo: no country list for {key} (lists of other cells are never borrowed)')
        elif not isinstance(cfg['geo'][key], dict) or set(cfg['geo'][key]) != {'include', 'exclude'} \
                or not all(isinstance(x, list) for x in cfg['geo'][key].values()):
            bad.append(f'geo.{key}: needs exactly two lists, include and exclude ([] is allowed)')
        else:
            for part in ('include', 'exclude'):
                for cc in cfg['geo'][key][part]:
                    need(isinstance(cc, str) and re.fullmatch('[A-Z]{2}', cc),
                         f'geo.{key}.{part}: {cc!r} must be a quoted two-letter country code')
                    need(cc != 'UK', f'geo.{key}.{part}: the United Kingdom is "GB", not "UK"')
        for f in ('link', 'message', 'headline'):
            need((cfg['copy'].get(key) or {}).get(f), f'copy: {key} has no {f}')
        for a in c['accounts']:
            acc = cfg['accounts'].get(a)
            if not acc:
                bad.append(f'accounts: missing {a}')
            else:
                need(c['funnel'] in (acc.get('funnels') or []), f'accounts.{a}: funnel {c["funnel"]} is not allowed')
    _stop_if(bad)


def cell_key(c):
    return f'{c["funnel"]}|{c["lang"]}'


def warnings(cfg):
    out = []
    for c in cfg['cells']:
        geo = cfg['geo'][cell_key(c)]
        if (set(geo['include']) or EU) & EU - set(geo['exclude']):
            out += [f'{cell_key(c)} covers the EU, but accounts.{a}.dsa is empty. Meta may refuse these ad sets'
                    for a in c['accounts'] if not (cfg['accounts'][a].get('dsa') or {}).get('beneficiary')]
    return out


def minor_units(cfg):
    return 1 if cfg['currency'] in NO_CENTS else 100


def token(cfg):
    t = os.environ.get(cfg['meta']['token_env'], '').strip()
    if not t:
        raise ConfigError(f'missing environment variable {cfg["meta"]["token_env"]}')
    return t
