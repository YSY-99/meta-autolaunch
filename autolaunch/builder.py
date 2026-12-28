"""Builds one ad set: files -> campaign -> ad set (off) -> ads -> verification -> turned on, if the config says so."""
import datetime as dt
import hashlib
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from . import config, meta_client, naming

# Which image goes where in a multi-size ad. Anything not listed gets the default image.
STORY = {'publisher_platforms': ['facebook', 'instagram'], 'facebook_positions': ['story', 'facebook_reels'],
         'instagram_positions': ['story', 'reels']}
WIDE = {'publisher_platforms': ['facebook'], 'facebook_positions': ['right_hand_column', 'search']}
FEED = {'publisher_platforms': ['facebook', 'instagram'], 'facebook_positions': ['feed'], 'instagram_positions': ['stream']}


class VerifyError(Exception):
    pass


def account_id(cfg, account):
    return str(cfg['accounts'][account]['account_id'])


def next_midnight(tz_name, now):
    """Ad sets start at the account's next midnight, so the first day of spend is a full day."""
    tz = ZoneInfo(tz_name)
    day = now.astimezone(tz).date() + dt.timedelta(days=1)
    return dt.datetime.combine(day, dt.time(), tzinfo=tz).strftime('%Y-%m-%dT%H:%M:%S%z')


def targeting(cfg, cell, acc):
    geo, au = cfg['geo'][cell], cfg['audience']
    area = {'countries': geo['include']} if geo['include'] else {'country_groups': ['worldwide']}
    t = {'age_min': au['age_min'], 'age_max': au['age_max'], 'geo_locations': area,
         'targeting_automation': {'advantage_audience': int(au['advantage_audience'])}}
    if geo['exclude']:
        t['excluded_geo_locations'] = {'countries': geo['exclude']}
    locales = (cfg['languages'][cell.split('|')[1]] or {}).get('locales')
    if locales:
        t['locales'] = locales
    if acc.get('excluded_audiences'):
        t['excluded_custom_audiences'] = [{'id': str(a)} for a in acc['excluded_audiences']]
    return t                                     # no publisher_platforms: that is what Advantage+ Placements means


def adset_payload(cfg, group, name, campaign_id, start):
    acc, la, unit = cfg['accounts'][group.account], cfg['launch'], config.minor_units(cfg)
    p = {'name': name, 'campaign_id': campaign_id, 'status': 'PAUSED', 'start_time': start,
         'daily_budget': round(la['adset_budget'] * unit), 'billing_event': la['billing_event'],
         'optimization_goal': la['optimization_goal'], 'bid_strategy': la['bid_strategy'],
         'targeting': targeting(cfg, group.cell, acc), 'attribution_spec': acc['attribution'],
         'promoted_object': cfg['funnels'][group.cell.split('|')[0]]['promoted_object']}
    if la['bid_strategy'] in config.CAPPED:
        p['bid_amount'] = round(la['bid_amount'] * unit)
    dsa = acc.get('dsa') or {}
    if dsa.get('beneficiary'):
        p.update(dsa_beneficiary=dsa['beneficiary'], dsa_payor=dsa.get('payor') or dsa['beneficiary'])
    return p


def size_rules(shapes):
    """Placement rules for a multi-size ad. The last one is empty: it covers every placement the others do not."""
    default = next(s for s in ('square', 'portrait', 'wide', 'story') if s in shapes)
    rules = [(s, spec) for s, spec in (('story', STORY), ('wide', WIDE), ('portrait', FEED)) if s in shapes and s != default]
    return [{'image_label': {'name': s}, 'customization_spec': spec, 'priority': i}
            for i, (s, spec) in enumerate(rules + [(default, {})], 1)]


def creative_spec(cfg, group, c, assets):
    acc, text, cta = cfg['accounts'][group.account], cfg['copy'][group.cell], cfg['launch']['call_to_action']
    story = {'page_id': str(acc['page_id'])}
    if acc.get('instagram_id'):
        story['instagram_user_id'] = str(acc['instagram_id'])
    spec = {'object_story_spec': story, 'url_tags': cfg['launch']['url_tags'],
            # otherwise Meta may add products from the advertiser's catalog to the ad
            'degrees_of_freedom_spec': {'creative_features_spec': {'product_extensions': {'enroll_status': 'OPT_OUT'}}}}
    desc, shown = text.get('description'), text.get('display_link')
    if c.media == 'video':
        story['video_data'] = {'video_id': assets['video'], 'image_hash': assets['thumb'], 'title': text['headline'],
                               'message': text['message'], 'call_to_action': {'type': cta, 'value': {'link': text['link']}}}
        if desc:
            story['video_data']['link_description'] = desc
    elif len(assets) == 1:
        story['link_data'] = {'link': text['link'], 'message': text['message'], 'name': text['headline'],
                              'image_hash': next(iter(assets.values())), 'call_to_action': {'type': cta}}
        if shown:
            story['link_data']['caption'] = shown
        if desc:
            story['link_data']['description'] = desc
    else:
        spec['asset_feed_spec'] = {
            'images': [{'hash': h, 'adlabels': [{'name': shape}]} for shape, h in assets.items()],
            'bodies': [{'text': text['message']}], 'titles': [{'text': text['headline']}],
            'link_urls': [{'website_url': text['link'], **({'display_url': shown} if shown else {})}],
            'call_to_action_types': [cta], 'ad_formats': ['SINGLE_IMAGE'], 'optimization_type': 'PLACEMENT',
            'asset_customization_rules': size_rules(assets)}
        if desc:
            spec['asset_feed_spec']['descriptions'] = [{'text': desc}]
    return spec


def upload(cfg, meta, store, acc, c):
    """Each file is uploaded once per account, then reused by content hash."""
    def once(kind, path, fn):
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        got = store.asset(acc, digest, kind)
        if not got:
            got = fn()
            store.save_asset(acc, digest, kind, got)
        return got

    if c.media == 'image':
        return {shape: once('image', p, lambda p=p: meta.upload_image(acc, p)) for shape, p in c.files.items()}
    path = next(iter(c.files.values()))

    def cover():
        work = Path(cfg['paths']['work'])
        work.mkdir(parents=True, exist_ok=True)
        return meta.upload_image(acc, meta_client.thumbnail(path, work / f'{hashlib.sha256(path.encode()).hexdigest()[:16]}.jpg'))
    return {'video': once('video', path, lambda: meta.upload_video(acc, path)), 'thumb': once('thumb', path, cover)}


def next_number(cfg, meta, store):
    """Ask Meta for the next number across all accounts: a local counter misses campaigns made by hand."""
    names = store.campaign_names()
    for acc in {account_id(cfg, a) for a in cfg['accounts']}:
        names += [c['name'] for c in meta.campaigns(acc, f'{cfg["naming"]["prefix"]}-')]
    return max([naming.campaign_number(cfg, n) for n in names] or [0]) + 1


def current_campaign(cfg, meta, store, cell, account):
    """The newest part of the cell's campaign in this account: {id, name, status, part} or None.

    An archived campaign cannot be turned on again: it only keeps its part number, and the next part opens.
    """
    funnel, lang = cell.split('|')
    acc = account_id(cfg, account)
    rows = {c['id']: c for c in store.fresh_campaigns(cell, acc)}
    rows.update({c['id']: c for c in meta.campaigns(acc, naming.campaign_head(cfg, funnel, lang))})
    ours = []
    for c in rows.values():
        p = naming.parse_campaign(cfg, c['name'])
        if p and (p['funnel'], p['lang']) == (funnel, lang):
            ours.append({**c, 'part': p['part']})
    return max(ours, key=lambda c: c['part'], default=None)


def ensure_campaign(cfg, meta, store, group, day):
    """Fill the current campaign, open the next part when it is full. A campaign turned off by a human stays off."""
    last = current_campaign(cfg, meta, store, group.cell, group.account)
    if last and last['status'] != 'ARCHIVED':
        if last['status'] != 'ACTIVE':
            raise VerifyError(f'campaign {last["name"]} is off')
        if meta.count_adsets(last['id']) < cfg['limits']['adsets_per_campaign']:
            return last['id']
    name = naming.campaign(cfg, next_number(cfg, meta, store), day, *group.cell.split('|'), last['part'] + 1 if last else 1)
    acc = account_id(cfg, group.account)
    cid = meta.create_campaign(acc, name, cfg)
    store.add_campaign(cid, group.cell, acc, name)
    return cid


def countries(targeting):
    return [sorted((targeting.get(k) or {}).get('countries') or []) for k in ('geo_locations', 'excluded_geo_locations')]


def moment(text):
    return dt.datetime.strptime(text, '%Y-%m-%dT%H:%M:%S%z') if text else None


def verify(meta, adset_id, want, keys):
    """Read the ad set back after writing: "success" does not mean the fields are right.

    Status is not compared here.
    """
    got = meta.adset(adset_id)
    bad = [f for f in ('campaign_id', 'daily_budget', 'bid_strategy', 'bid_amount') if str(got.get(f)) != str(want.get(f))]
    promoted = got.get('promoted_object') or {}
    bad += [k for k, v in want['promoted_object'].items() if str(promoted.get(k)) != str(v)]

    def windows(spec):
        return sorted((x['event_type'], int(x['window_days'])) for x in spec or [])
    if windows(got.get('attribution_spec')) != windows(want['attribution_spec']):
        bad.append('attribution_spec')
    if countries(got.get('targeting') or {}) != countries(want['targeting']):
        bad.append('countries')
    if moment(got.get('start_time')) != moment(want['start_time']):
        bad.append('start_time')
    if sorted(a['name'] for a in meta.ads(adset_id)) != sorted(keys):
        bad.append('ads')
    if bad:
        raise VerifyError(f'ad set {adset_id}: mismatch in {", ".join(bad)}')
    return got


def blame(store, name, c, action):
    """Remember which creative broke the ad set, so that it stops holding back the good ones."""
    try:
        return action()
    except requests.RequestException:
        raise
    except (meta_client.MetaError, OSError, subprocess.SubprocessError) as e:
        if not (getattr(e, 'kind', '') or getattr(e, 'transient', False)):
            store.refuse_ad(name, c.key, str(e))
        raise


def build(cfg, meta, store, group, name, day, start):
    """The ad set is created off and its ID is saved at once, so a failure at any later step cannot spend money."""
    acc = account_id(cfg, group.account)
    assets = {c.key: blame(store, name, c, lambda c=c: upload(cfg, meta, store, acc, c)) for c in group.items}  # before the campaign exists
    payload = adset_payload(cfg, group, name, ensure_campaign(cfg, meta, store, group, day), start)
    adset_id = meta.create_adset(acc, payload)
    store.set_adset(name, adset_id, payload)
    for c in group.items:
        spec = creative_spec(cfg, group, c, assets[c.key])
        store.set_ad(name, c.key, blame(store, name, c, lambda c=c, spec=spec: meta.create_ad(acc, adset_id, c.key, spec)))
    verify(meta, adset_id, payload, [c.key for c in group.items])
    if cfg['launch']['status'] == 'ACTIVE':
        store.set_status(name, 'activating')
        meta.update(adset_id, status='ACTIVE')
        if meta.adset(adset_id)['status'] != 'ACTIVE':
            raise VerifyError(f'ad set {adset_id}: did not turn on')
    store.set_status(name, 'created')
    return adset_id
