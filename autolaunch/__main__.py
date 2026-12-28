"""python -m autolaunch demo | check | plan | run   [--config config.yaml]"""
import argparse
import logging
import sys
import tempfile
from pathlib import Path

import requests

from . import catalog, config, demo, runner
from .meta_client import MetaClient, MetaError
from .store import Store

try:
    import fcntl
except ImportError:           # Windows: no lock, just do not start two runs at once
    fcntl = None


def main():
    ap = argparse.ArgumentParser(prog='autolaunch')
    ap.add_argument('command', choices=['demo', 'check', 'plan', 'run'])
    ap.add_argument('--config', default='config.yaml')
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if a.command == 'demo':
        with tempfile.TemporaryDirectory() as d:
            demo.main(d)
        return 0
    try:
        cfg = config.load(a.config)
        if a.command == 'check':
            lines, problems = catalog.summary(cfg, catalog.load(cfg))
            print('\n'.join(lines + [f'WARNING: {p}' for p in problems + config.warnings(cfg)]))
            print('Config is valid. IDs and access are checked only by `plan`')
            return 0
        if cfg['mode'] == 'off':
            print('mode: off - nothing to do')
            return 0
        meta = MetaClient(config.token(cfg), cfg['meta']['api_version'])
    except config.ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    store = Store(cfg['paths']['db'])
    lock = open(Path(cfg['paths']['db']).with_suffix('.lock'), 'w')
    try:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)      # two runs at once would launch the same creatives
    except BlockingIOError:
        print('Another run is still in progress', file=sys.stderr)
        return 3
    try:
        res = runner.run(cfg, meta, store, live=a.command == 'run' and cfg['mode'] == 'live')
    except (config.ConfigError, MetaError, requests.RequestException):
        return 1                  # already in the report
    return 1 if res['failed'] or res['stop'] else 0


if __name__ == '__main__':
    sys.exit(main())
