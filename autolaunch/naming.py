"""All names live here. Put in your own naming, but change the builder and the parser together:
names are how the robot finds its campaigns and the next number."""
import re


def campaign_head(cfg, funnel, lang):
    """The part of the name that identifies a cell."""
    return cfg['naming']['separator'].join(['', cfg['naming']['marker'], funnel, lang, 'part '])


def campaign(cfg, num, day, funnel, lang, part):
    n = cfg['naming']
    return f'{n["prefix"]}-{num}{campaign_head(cfg, funnel, lang)}{part}{n["separator"]}{day}'


def parse_campaign(cfg, name):
    """-> {num, funnel, lang, part} or None if the campaign is not ours."""
    n = cfg['naming']
    bits = (name or '').split(n['separator'])
    if len(bits) < 5 or bits[1] != n['marker'] or not re.fullmatch(r'part \d+', bits[4]) or not campaign_number(cfg, name):
        return None
    return {'num': campaign_number(cfg, name), 'funnel': bits[2], 'lang': bits[3], 'part': int(bits[4][5:])}


def campaign_number(cfg, name):
    """Number of any campaign with our prefix, including those made by hand."""
    m = re.match(rf'{re.escape(cfg["naming"]["prefix"])}-(\d+)(?!\w)', name or '')
    return int(m[1]) if m else 0


def adset(cfg, day, group, seq):
    return cfg['naming']['separator'].join([f'{day} no.{seq}', group.lane, group.media, group.source])
