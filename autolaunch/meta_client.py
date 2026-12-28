"""Thin Meta Marketing API client. No other module talks to Meta."""
import json
import logging
import subprocess
import time
from pathlib import Path

import requests

log = logging.getLogger(__name__)
VOLUME = ('actor_id', 'ads_running_or_in_review_count', 'limit_on_ads_running_or_in_review')
AUTH = {190, 102, 10} | set(range(200, 300))
LIMIT = {4, 17, 32, 613, 80000, 80003, 80004, 80014}
CHUNK_FROM = 50 * 1024 * 1024            # large videos are uploaded in chunks
CAMPAIGN_STATES = ['ACTIVE', 'PAUSED', 'IN_PROCESS', 'WITH_ISSUES', 'ARCHIVED']
ADSET_STATES = ['ACTIVE', 'PAUSED', 'CAMPAIGN_PAUSED', 'IN_PROCESS', 'WITH_ISSUES']


class MetaError(Exception):
    def __init__(self, path, err, http=0):
        self.code, self.subcode = err.get('code'), err.get('error_subcode')
        self.transient = bool(err.get('is_transient')) or self.code in (1, 2) or http >= 500
        self.gone = self.code == 100 and self.subcode == 33       # not found, or no access to it
        self.kind = 'auth' if self.code in AUTH else 'limit' if self.code in LIMIT else ''
        text = err.get('error_user_msg') or err.get('message') or 'no message'
        super().__init__(f'{path}: code {self.code}/{self.subcode}: {text}')


class MetaClient:
    def __init__(self, token, version, waits=(5, 15)):
        self.url, self.waits = f'https://graph.facebook.com/{version}', waits
        self.http = requests.Session()
        self.http.headers['Authorization'] = f'Bearer {token}'     # in a header, so the token never lands in logs

    # --- requests ---
    def _call(self, method, path, retry, **kw):
        """Retry transient failures only. Auth and rate limit errors go straight up and stop the run."""
        kw.setdefault('timeout', 120)
        for i in range(len(self.waits) + 1):
            last = i == len(self.waits) or not retry
            try:
                r = self.http.request(method, f'{self.url}/{path}', **kw)
                try:
                    j = r.json()
                except ValueError:
                    raise MetaError(path, {'message': 'response is not JSON'}, r.status_code)
                if isinstance(j, dict) and 'error' in j:
                    raise MetaError(path, j['error'], r.status_code)
                return j
            except (MetaError, requests.RequestException) as e:
                if last or (isinstance(e, MetaError) and (e.kind or not e.transient)):
                    raise
                log.warning('%s: transient failure, retrying in %s s', path, self.waits[i])
                time.sleep(self.waits[i])

    def get(self, path, **params):
        return self._call('GET', path, True, params=_encode(params))

    def get_all(self, path, **params):
        rows, params = [], {'limit': 200, **params}
        while True:
            j = self.get(path, **params)
            rows += j.get('data') or []
            if not (j.get('paging') or {}).get('next'):
                return rows
            params['after'] = j['paging']['cursors']['after']

    def post(self, path, **data):
        """No auto-retry on writes: Meta may create the object and still return an error, so a retry would duplicate it."""
        return self._call('POST', path, False, data=_encode(data))

    # --- reads ---
    def account(self, acc):
        return self.get(f'act_{acc}', fields='timezone_name,currency')

    def campaigns(self, acc, contains):
        return self.get_all(f'act_{acc}/campaigns', fields='id,name,status', effective_status=CAMPAIGN_STATES,
                            filtering=[{'field': 'name', 'operator': 'CONTAIN', 'value': contains}])

    def count_adsets(self, campaign_id):
        return len(self.get_all(f'{campaign_id}/adsets', fields='id', effective_status=ADSET_STATES + ['ARCHIVED']))

    def adsets(self, acc):
        """{adset_id: row} for everything not archived or deleted."""
        rows = self.get_all(f'act_{acc}/adsets', fields='id,effective_status,daily_budget', effective_status=ADSET_STATES)
        return {r['id']: r for r in rows}

    def adset(self, adset_id):
        return self.get(adset_id, fields='status,campaign_id,daily_budget,promoted_object,attribution_spec,'
                        'bid_strategy,bid_amount,start_time,targeting')

    def ads(self, adset_id):
        return self.get_all(f'{adset_id}/ads', fields='id,name,effective_status')

    def page_room(self, acc, page_id, margin):
        """How many more ads fit on the page. None means Meta reported no limit."""
        for r in self.get(f'act_{acc}/ads_volume', page_id=page_id, fields=','.join(VOLUME)).get('data') or []:
            who, used, limit = (r.get(f) for f in VOLUME)
            if str(who or page_id) == str(page_id):
                return max(0, int(limit) - int(used or 0) - margin) if limit else None
        raise MetaError('ads_volume', {'message': 'empty response'})

    def spend(self, acc, day):
        rows = self.get_all(f'act_{acc}/insights', fields='spend', time_range={'since': day, 'until': day})
        return sum(float(r['spend']) for r in rows)

    def spend_by_adset(self, acc, day):
        rows = self.get_all(f'act_{acc}/insights', level='adset', fields='adset_id,spend',
                            time_range={'since': day, 'until': day})
        return {r['adset_id']: float(r['spend']) for r in rows}

    def spend_by_ad_name(self, acc, since, until):
        """[(campaign name, ad name, spend)]"""
        rows = self.get_all(f'act_{acc}/insights', level='ad', fields='campaign_name,ad_name,spend',
                            time_range={'since': since, 'until': until})
        return [(r['campaign_name'], r['ad_name'], float(r['spend'])) for r in rows]

    def lifetime_spend(self, adset_id):
        """{ad_id: spend}"""
        rows = self.get_all(f'{adset_id}/insights', level='ad', fields='ad_id,spend', date_preset='maximum')
        return {r['ad_id']: float(r['spend']) for r in rows}

    # --- files: safe to retry, no extra ad can appear ---
    def upload_image(self, acc, path):
        j = self._call('POST', f'act_{acc}/adimages', True, files={'filename': (Path(path).name, Path(path).read_bytes())})
        return next(iter(j['images'].values()))['hash']

    def upload_video(self, acc, path):
        path, edge = Path(path), f'act_{acc}/advideos'
        size = path.stat().st_size
        if size <= CHUNK_FROM:
            vid = self._call('POST', edge, True, data={'title': path.name}, timeout=900,
                             files={'source': (path.name, path.read_bytes(), 'video/mp4')})['id']
        else:
            s = self._call('POST', edge, True, data={'upload_phase': 'start', 'file_size': size})
            vid, ses, a, b = s['video_id'], s['upload_session_id'], int(s['start_offset']), int(s['end_offset'])
            with path.open('rb') as f:
                while a < b:
                    f.seek(a)
                    r = self._call('POST', edge, True, timeout=300, files={'video_file_chunk': (path.name, f.read(b - a))},
                                   data={'upload_phase': 'transfer', 'upload_session_id': ses, 'start_offset': a})
                    a, b = int(r['start_offset']), int(r['end_offset'])
            self._call('POST', edge, True, data={'upload_phase': 'finish', 'upload_session_id': ses, 'title': path.name})
        self._wait_video(vid)
        return vid

    def _wait_video(self, vid, timeout=600):
        end = time.time() + timeout
        while time.time() < end:
            st = (self.get(vid, fields='status').get('status') or {}).get('video_status')
            if st == 'ready':
                return
            if st == 'error':
                raise MetaError(vid, {'message': 'Meta failed to process the video'})
            time.sleep(10)
        raise MetaError(vid, {'message': 'video processing timed out'})

    # --- writes ---
    def create_campaign(self, acc, name, cfg):
        # on, but empty: money is controlled by ad sets, which are always created off
        la = cfg['launch']
        return self.post(f'act_{acc}/campaigns', name=name, objective=la['objective'], status='ACTIVE',
                         buying_type='AUCTION', special_ad_categories=la['special_ad_categories'],
                         special_ad_category_country=la.get('special_ad_category_countries') or None, is_adset_budget_sharing_enabled='false')['id']

    def create_adset(self, acc, payload):
        return self.post(f'act_{acc}/adsets', **payload)['id']

    def create_ad(self, acc, adset_id, name, creative):
        return self.post(f'act_{acc}/ads', name=name, adset_id=adset_id, creative=creative, status='ACTIVE')['id']

    def update(self, obj_id, **fields):
        self.post(obj_id, **fields)


def _encode(d):
    return {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in d.items() if v is not None}


def thumbnail(video, out):
    """Video cover: the frame at 0.5 s. Needs ffmpeg."""
    subprocess.run(['ffmpeg', '-y', '-ss', '0.5', '-i', str(video), '-frames:v', '1', '-q:v', '2', str(out)],
                   capture_output=True, timeout=60, check=True)
    return str(out)
