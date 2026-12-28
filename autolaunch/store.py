"""Launch ledger (SQLite): one row per ad set and one per ad.

Ad set statuses: reserved - booked before writing to Meta, the ad set is off or does not exist yet;
activating - verified, being turned on; created - done; failed - rejected, its creatives are free again.
"""
import json
import sqlite3
from pathlib import Path

SCHEMA = '''
CREATE TABLE IF NOT EXISTS adsets (
  name TEXT PRIMARY KEY, day TEXT NOT NULL, cell TEXT NOT NULL, account TEXT NOT NULL, account_id TEXT NOT NULL,
  budget REAL NOT NULL, status TEXT NOT NULL DEFAULT 'reserved', adset_id TEXT, payload TEXT,
  has_spent INTEGER DEFAULT 0, error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS ads (
  adset_name TEXT NOT NULL, creative_key TEXT NOT NULL, ad_id TEXT, error TEXT, PRIMARY KEY (adset_name, creative_key));
CREATE TABLE IF NOT EXISTS campaigns (campaign_id TEXT PRIMARY KEY, cell TEXT, account_id TEXT, name TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS assets (account_id TEXT, digest TEXT, kind TEXT, value TEXT,
  PRIMARY KEY (account_id, digest, kind));
'''


class Store:
    def __init__(self, path):
        if path != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def q(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, args)]

    def write(self, sql, *args):
        with self.db:
            self.db.execute(sql, args)

    def history(self):
        """{(creative key, cell): attempts, oldest first}"""
        out = {}
        for r in self.q('SELECT s.*, a.creative_key, a.ad_id, a.error AS ad_error FROM adsets s JOIN ads a ON a.adset_name = s.name ORDER BY s.rowid'):
            out.setdefault((r['creative_key'], r['cell']), []).append(r)
        return out

    def made_on(self, day):
        return self.q("SELECT * FROM adsets WHERE day = ? AND status != 'failed'", day)

    def next_seq(self, day):
        return self.q('SELECT COUNT(*) AS n FROM adsets WHERE day = ?', day)[0]['n'] + 1

    def kept(self, account_id):
        return self.q("SELECT * FROM adsets WHERE account_id = ? AND status != 'failed'", account_id)

    def open_rows(self):
        return self.q("SELECT * FROM adsets WHERE status IN ('reserved', 'activating') ORDER BY rowid")

    def row(self, name):
        return self.q('SELECT * FROM adsets WHERE name = ?', name)[0]

    def reserve(self, day, group, account_id, name, budget):
        with self.db:                       # one transaction: the whole group is reserved or nothing is
            self.db.execute('INSERT INTO adsets(name, day, cell, account, account_id, budget) VALUES (?,?,?,?,?,?)',
                            (name, day, group.cell, group.account, account_id, budget))
            self.db.executemany('INSERT INTO ads(adset_name, creative_key) VALUES (?,?)',
                                [(name, c.key) for c in group.items])

    def set_adset(self, name, adset_id, payload):
        self.write('UPDATE adsets SET adset_id = ?, payload = ? WHERE name = ?', adset_id, json.dumps(payload), name)

    def set_ad(self, name, key, ad_id):
        self.write('UPDATE ads SET ad_id = ? WHERE adset_name = ? AND creative_key = ?', ad_id, name, key)

    def refuse_ad(self, name, key, error):
        self.write('UPDATE ads SET error = ? WHERE adset_name = ? AND creative_key = ?', error, name, key)

    def made_since(self, day):
        return self.q("SELECT cell FROM adsets WHERE day >= ? AND status != 'failed'", day)

    def ad_keys(self, name):
        return [r['creative_key'] for r in self.q('SELECT creative_key FROM ads WHERE adset_name = ?', name)]

    def set_status(self, name, status, error=None):
        self.write('UPDATE adsets SET status = ?, error = COALESCE(?, error) WHERE name = ?', status, error, name)

    def mark_spent(self, adset_id):
        self.write('UPDATE adsets SET has_spent = 1 WHERE adset_id = ?', adset_id)

    def add_campaign(self, campaign_id, cell, account_id, name):
        self.write('INSERT INTO campaigns(campaign_id, cell, account_id, name) VALUES (?,?,?,?)',
                   campaign_id, cell, account_id, name)

    def fresh_campaigns(self, cell, account_id):
        """Created within the last hour: Meta search may not show a fresh campaign yet."""
        return self.q('''SELECT campaign_id AS id, name, 'ACTIVE' AS status FROM campaigns WHERE cell = ?
                         AND account_id = ? AND created_at >= datetime('now', '-1 hour')''', cell, account_id)

    def campaign_names(self):
        return [r['name'] for r in self.q('SELECT name FROM campaigns')]

    def asset(self, account_id, digest, kind):
        r = self.q('SELECT value FROM assets WHERE account_id = ? AND digest = ? AND kind = ?', account_id, digest, kind)
        return r[0]['value'] if r else None

    def save_asset(self, account_id, digest, kind, value):
        self.write('INSERT OR REPLACE INTO assets VALUES (?,?,?,?)', account_id, digest, kind, value)
