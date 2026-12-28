"""Creative catalog: which files exist and what they are.

To read from cloud storage or your own database, replace load(): the rest only needs a list of Creative.

File name: <concept>_<variant number>[_<W>x<H>].<extension>
Images with the same name and different sizes become one ad with an image per placement.
"""
import csv
import logging
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .config import ConfigError, cell_key

log = logging.getLogger(__name__)
MEDIA = {'.jpg': 'image', '.jpeg': 'image', '.png': 'image', '.mp4': 'video', '.mov': 'video'}
SIZE = re.compile(r'_(\d{3,4})x(\d{3,4})$', re.I)


@dataclass
class Creative:
    key: str                 # ad name and ledger key
    cell: str                # funnel|language
    media: str               # image | video
    files: dict = field(default_factory=dict)     # {shape: path}
    concept: str = ''
    score: float = 0.0
    lane: str = ''


def shape_of(stem):
    """story 9:16, portrait 4:5, square 1:1, wide 16:9 or 1.91:1; '' if there is no size or the ratio is unusual."""
    m = SIZE.search(stem)
    ratio = int(m[1]) / int(m[2]) if m and int(m[2]) else 0
    for shape, targets in {'story': [9 / 16], 'portrait': [4 / 5], 'square': [1], 'wide': [16 / 9, 1.91]}.items():
        if any(abs(ratio / t - 1) < 0.02 for t in targets):
            return shape
    return ''


def concept_of(key):
    """Concept = the name without its size and variant number. Adapt this rule to your own naming."""
    name = SIZE.sub('', key).lower()
    return re.sub(r'([-_]\d+)+$', '', name) or name


def clean(name):
    """One spelling for keys: file systems and Meta may store spaces and accents differently."""
    return unicodedata.normalize('NFC', ' '.join(name.split()))


def folder_of(cfg, cell):
    return Path(cfg['paths']['creatives']).joinpath(*cell.split('|'))


def load(cfg):
    scores, out = load_scores(cfg), []
    for cell in map(cell_key, cfg['cells']):
        found, folder = defaultdict(dict), folder_of(cfg, cell)
        for p in sorted(folder.iterdir()) if folder.is_dir() else []:
            media = MEDIA.get(p.suffix.lower())
            if not media or p.name.startswith('.'):
                continue
            shape = shape_of(p.stem)
            # videos keep the size in their key: only images are merged into one multi-size ad
            key = SIZE.sub('', p.stem) if shape and media == 'image' else p.stem
            key = clean(key)
            if shape in found[key, media]:
                log.warning('%s: second file of the same shape for %s, skipping %s', cell, key, p.name)
                continue
            found[key, media][shape] = str(p)
        used = set()
        for (key, media), files in found.items():
            if key in used:
                log.warning('%s: %s is both an image and a video, skipping the second', cell, key)
                continue
            used.add(key)
            if len(files) > 1:
                files.pop('', None)
            score, lane = scores.get((key, cell), (0.0, cfg['lanes'][0]))
            out.append(Creative(key, cell, media, files, concept_of(key), score, lane))
    return out


def load_scores(cfg):
    """{(key, cell): (score, lane)}. Accepts files saved by Excel: a BOM, semicolons, decimal commas."""
    p = Path(cfg['paths']['scores'])
    if not p.exists():
        return {}
    text = p.read_text(encoding='utf-8-sig').splitlines()
    rows = csv.DictReader(text, delimiter=';' if text and ';' in text[0] else ',')
    missing = {'key', 'funnel', 'lang', 'score'} - set(rows.fieldnames or [])
    if missing:
        raise ConfigError(f'{p.name}: missing columns: {", ".join(sorted(missing))}')
    out = {}
    for n, r in enumerate(rows, 2):
        try:
            score = float((r['score'] or '0').replace(',', '.'))
        except ValueError:
            raise ConfigError(f'{p.name}, line {n}: score {r["score"]!r} is not a number')
        lane = r.get('lane') or cfg['lanes'][0]
        if lane not in cfg['lanes']:
            raise ConfigError(f'{p.name}, line {n}: unknown lane {lane!r}, config has {", ".join(cfg["lanes"])}')
        key = Path(r['key']).stem if Path(r['key']).suffix.lower() in MEDIA else r['key']
        out[clean(key), f'{r["funnel"]}|{r["lang"]}'] = (score, lane)
    return out


def summary(cfg, creatives):
    """-> (lines for `check`, problems worth showing in every report)"""
    count = Counter(c.cell for c in creatives)
    lines, problems = [], []
    for cell in map(cell_key, cfg['cells']):
        lines.append(f'{cell}: {count[cell]} creatives')
        if not folder_of(cfg, cell).is_dir():
            problems.append(f'{cell}: folder not found: {folder_of(cfg, cell)}')
        elif not count[cell]:
            problems.append(f'{cell}: no images or videos in {folder_of(cfg, cell)}')
    lost = [k for k, cell in load_scores(cfg).keys() - {(c.key, c.cell) for c in creatives}]
    if lost:
        problems.append(f'scores without a matching file: {len(lost)}, for example {sorted(lost)[0]}')
    return lines, problems
