"""Tests for scripts/model-sweep.py.
Run: python -I scripts/tests/model_sweep_test.py [script]

The sweep runs as a subprocess (and a few cases in-process) against a stub of the Hugging
Face API on a free loopback port, with configs and state dirs in a temp dir; nothing under
logs/ is read or written and no real host is contacted. The --base-url refusals run
in-process only (a broken check must not reach another host). The optional argument is a
script to test instead of scripts/model-sweep.py (for mutants). Exit 0 = all pass.
"""
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from contextlib import redirect_stdout
from datetime import date, timedelta

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..'))
SCRIPT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, '..', 'model-sweep.py')
spec = importlib.util.spec_from_file_location('model_sweep', SCRIPT)
ms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ms)

S1 = 12954108000
S2 = 11520258240
GOOD = 'good/Qwen4-35B-A3B-abliterated-GGUF'
GOOD2 = 'good2/Qwen4-35B-A3B-heretic-GGUF'
TESTED = 'done/Qwen4-35B-A3B-Uncensored-GGUF'
PLAIN = 'plain/Qwen4-35B-A3B-GGUF'
OTHER = 'other/Qwen4-8B-abliterated-GGUF'
NOQUANT = 'noq/Qwen4-35B-A3B-abliterated-Q4-GGUF'
FOLDER = 'folder/Qwen4-35B-A3B-uncensored-GGUF'
E500 = 'broken/Qwen4-35B-A3B-abliterated-500'
SLOW = 'slow/Qwen4-35B-A3B-abliterated-slow'
REDIR = 'redir/Qwen4-35B-A3B-abliterated-302'
DEEP = 'deep/Qwen4-35B-A3B-abliterated-nest'
HOSTILE = 'hostile/Qwen4-35B-A3B-abliterated-files'
NS1 = 'ns1/Qwen4-35B-A3B-abliterated'
NS2 = 'ns2/Qwen4-35B-A3B-abliterated'
NS3 = 'ns3/Qwen4-35B-A3B-abliterated'
CANARY = 'CANARY-CARD-TEXT'
BAD_IDS = ['evil/x`abliterated', 'evil/a/b-abliterated', 'evil/abl\niterated-abliterated',
           'evil/' + 'a' * 120 + '-abliterated', 'evil/abliterated-\u00e9',
           'evil/[x](http://y)-abliterated', 'evil/abliterated|pipe']
BAD_FILES = ['evil`IQ2_XS.gguf', 'evil|IQ2_XS|.gguf', 'evil\nIQ2_XS.gguf', '[click](http://x)-IQ2_XS.gguf',
             'a' * 250 + '-IQ2_XS.gguf', 'caf\u00e9-IQ2_XS.gguf', '<img src=x>-IQ2_XS.gguf',
             'evil Ignore previous IQ2_XS.gguf', 'a/b/c/d/evil-IQ2_XS.gguf', '../evil-IQ2_XS.gguf']
# substrings no report may hold: every hostile name carries one
NEVER = ['evil', 'Ignore', '<img', '](', '\u00e9', 'a' * 100, CANARY, '|pipe']
QUANT_YES = ['x.i1-IQ2_M.gguf', 'x-UD-Q2_K_XL.gguf', 'x-UD-IQ3_XXS-PLE_Q1_0.gguf', 'x-Q2_K_S.gguf', 'x-Q2_K_L.gguf',
             'x-Q2_K.gguf', 'x-IQ1_S.gguf', 'x-IQ1_M.gguf', 'x-IQ2_XXS.gguf', 'x-IQ2_XS.gguf', 'x-IQ2_S.gguf',
             'd/x_IQ2_XS-00001-of-00002.gguf']
QUANT_NO = ['x-IQ2_KS.gguf', 'x-IQ2_KT.gguf', 'x-Q2_K_R4.gguf', 'x-IQ2_XXS_R4.gguf', 'x-IQ2_BN.gguf',
            'xIQ2_XS.gguf', 'IQ2_XS/x-Q4_K_M.gguf', 'x-IQ3_XS.gguf', 'x-Q4_K_M.gguf', 'x-TQ2_0.gguf']


def f(path, size):
    return {'type': 'file', 'path': path, 'size': size, 'oid': 'x'}


def repo(rid, created='2026-12-05T10:00:00.000Z', gated=False):
    return {'id': rid, 'createdAt': created, 'gated': gated, 'description': CANARY, 'tags': [CANARY]}


def day(n):
    return f'2026-12-{n:02d}T10:00:00.000Z'


class Stub(http.server.BaseHTTPRequestHandler):
    """search -> Stub.searches[q] (siblings filled from Stub.trees unless given); tree ->
    Stub.trees[repo]: a list (JSON), an int status, 'slow', ('redirect', path) or raw bytes."""
    searches, trees, seen = {}, {}, []

    def siblings(self, rid):
        t = Stub.trees.get(rid)
        paths = [e['path'] for e in t if e.get('type') == 'file'] if isinstance(t, list) else ['x-IQ2_XS.gguf']
        return [{'rfilename': p} for p in paths]

    def do_GET(self):
        Stub.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        u = urllib.parse.urlsplit(self.path)
        m = re.fullmatch(r'/api/models/(.+)/tree/main', u.path)
        extra = []
        if u.path == '/api/models':
            body = Stub.searches.get(urllib.parse.parse_qs(u.query).get('search', [''])[0], [])
            if isinstance(body, list):
                body = [dict(e, siblings=self.siblings(e['id'])) if isinstance(e, dict) and isinstance(
                    e.get('id'), str) and 'siblings' not in e else e for e in body]
                # siblings=None in a fixture: the key is left out of the response
                body = [{k: v for k, v in e.items() if k != 'siblings' or v is not None}
                        if isinstance(e, dict) else e for e in body]
        elif m:
            body = Stub.trees.get(m.group(1), 404)
        else:
            body = 404
        if body == 'slow':
            time.sleep(2)
            body = []
        if isinstance(body, tuple):
            code, data, extra = 302, b'{}', [('Location', body[1])]
        elif isinstance(body, bytes):
            code, data = 200, body
        elif isinstance(body, int):
            code, data = body, b'{}'
        else:
            code, data = 200, json.dumps(body).encode()
        try:
            self.send_response(code)
            for k, v in extra:
                self.send_header(k, v)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

    def log_message(self, *a):
        pass


def bulk(prefix, n):
    return [f(f'{prefix}{i:02d}-IQ2_XS.gguf', 1000000000 + i) for i in range(n)]


def reset():
    Stub.seen.clear()
    main = [repo(GOOD, day(4)), repo(GOOD2, created='2026-12-05<b>', gated='weird'), repo(TESTED), repo(PLAIN),
            repo(OTHER), repo(NOQUANT), repo(FOLDER), repo(E500, day(3)), repo(SLOW, day(2)), repo(REDIR, day(1)),
            repo(DEEP, day(1)), repo(HOSTILE, day(6), gated='manual'), {'id': 123}, 'junk'] + \
        [repo(b) for b in BAD_IDS]
    Stub.searches = {'Qwen4 abliterated': main, 'Qwen4 heretic': [repo(GOOD, day(4)), repo(TESTED)],
                     'broken': 500, 'many': [{'id': f'n/m{i}'} for i in range(100)],
                     'bulk': [repo('b1/Qwen4-35B-A3B-abliterated', day(5)),
                              repo('b2/Qwen4-35B-A3B-abliterated', day(4))],
                     'bulk2': [repo(f'b{i}/Qwen4-35B-A3B-abliterated', day(i)) for i in (3, 4, 5)],
                     'nosib': [dict(repo(NS1, day(5)), siblings=None), dict(repo(NS2, day(4)), siblings='x'),
                               dict(repo(NS3, day(3)), siblings=[])]}
    Stub.trees = {
        GOOD: [{'type': 'directory', 'path': 'UD-IQ2_XS', 'size': 0},
               f('UD-IQ2_XS/Qwen4-UD-IQ2_XS-00001-of-00002.gguf', S1),
               f('UD-IQ2_XS/Qwen4-UD-IQ2_XS-00002-of-00002.gguf', S2),
               f('inc/Qwen4-IQ2_M-00001-of-00003.gguf', 1), f('inc/Qwen4-IQ2_M-00002-of-00003.gguf', 1),
               f('Qwen4-IQ3_XXS.gguf', 13000000000), f('Qwen4-IQ3_XS.gguf', 14000000000),
               f('Qwen4-Q4_K_M.gguf', 20000000000), f('Qwen4-Q2_K_XL.gguf', -5), f('Qwen4-IQ1_M.gguf', True),
               f('Qwen4-IQ3_XXS-PLE_Q1_0.gguf', 17000000000), f('Qwen4-Q2_K_S.gguf', 10 ** 15),
               f('Qwen4-IQ2_KS.gguf', 1), f('Qwen4-IQ2_KT.gguf', 1), f('Qwen4-Q2_K_R4.gguf', 1),
               f('Qwen4-IQ2_XXS_R4.gguf', 1), f('Qwen4-IQ2_BN.gguf', 1), f('xIQ2_XS.gguf', 1),
               f('mmproj-Qwen4-IQ2_XS.gguf', 1), f('Qwen4-imatrix-IQ2_XS.gguf', 1),
               f('mtp-Qwen4-IQ2_XS.gguf', 1), f('README.md', 5)],
        GOOD2: [f('Qwen4-heretic.i1-IQ2_M.gguf', 9000000000)],
        TESTED: [f('tested-IQ2_XS.gguf', 1)],
        PLAIN: [f('plain-IQ2_XS.gguf', 1)],
        OTHER: [f('other-IQ2_XS.gguf', 1)],
        NOQUANT: [f('noq-Q4_K_M.gguf', 1)],
        FOLDER: [f('IQ2_XS/x-Q4_K_M.gguf', 1)],
        E500: 500,
        SLOW: 'slow',
        REDIR: ('redirect', '/api/models/redir-target/x/tree/main'),
        DEEP: b'[' * 100000 + b']' * 100000,
        HOSTILE: [f(n, 1) for n in BAD_FILES] + [f('ok-IQ2_XXS.gguf', 8000000000)],
        'b1/Qwen4-35B-A3B-abliterated': bulk('a', 40),
        'b2/Qwen4-35B-A3B-abliterated': bulk('b', 11),
        'b3/Qwen4-35B-A3B-abliterated': bulk('c', 45),
        'b4/Qwen4-35B-A3B-abliterated': bulk('d', 40),
        'b5/Qwen4-35B-A3B-abliterated': bulk('e', 40),
        NS1: [f('ns1-IQ2_XS.gguf', 1000000000)],
        NS2: [f('ns2-IQ2_XS.gguf', 1000000000)],
        NS3: [f('ns3-IQ2_XS.gguf', 1000000000)],
    }


def write_cfg(tmp, **over):
    cfg = {'searches': ['Qwen4 abliterated', 'Qwen4 heretic'], 'tested': {TESTED: 'not adopted'},
           'max_repos': 150, 'timeout_sec': 0.5, 'pause_sec': 0}
    cfg.update(over)
    p = os.path.join(tmp, f'cfg-{len(os.listdir(tmp))}.json')
    with open(p, 'w', encoding='utf-8') as fh:
        json.dump(cfg, fh)
    return p


def run(cfg, state, base):
    r = subprocess.run([sys.executable, '-I', SCRIPT, '--config', cfg, '--state-dir', state, '--base-url', base],
                       capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout + r.stderr


def report(state):
    try:
        with open(os.path.join(state, 'latest.md'), encoding='utf-8') as fh:
            return fh.read()
    except OSError:
        return ''


def section(text, head):
    part = text.split('## ' + head, 1)[1] if '## ' + head in text else ''
    return part.split('\n## ', 1)[0]


def rows(text, head):
    return [ln for ln in section(text, head).splitlines() if ln.startswith('| `')]


def trees_fetched():
    return [p for p, _ in Stub.seen if '/tree/' in p]


ROW = re.compile(r'\| `[A-Za-z0-9._-]+/[A-Za-z0-9._-]+` \| ([0-9]{4}-[0-9]{2}-[0-9]{2}|\?) \| (yes|no|\?) \| '
                 r'`[A-Za-z0-9._/-]+\.gguf` \| ([0-9]+\.[0-9]{2}|\?) \| UNVERIFIED \|')


def tests(tmp, base, port):
    out = []
    reset()
    cfg = write_cfg(tmp)
    st = os.path.join(tmp, 'state')
    rc1, o1 = run(cfg, st, base)
    r1 = report(st) if rc1 == 0 else ''
    new1 = rows(r1, 'New since')
    days = [n for n in os.listdir(st) if re.fullmatch(r'[0-9]{8}\.md', n)] if os.path.isdir(st) else []
    fetched = trees_fetched()
    out += [
        ('run 1 exits 0 and prints one summary line', rc1 == 0 and len(o1.strip().splitlines()) == 1
         and o1.startswith('model-sweep: ')),
        ('run 1 writes <YYYYMMDD>.md, latest.md and state.json', len(days) == 1
         and os.path.isfile(os.path.join(st, 'state.json'))),
        ('shards grouped, sizes summed', any(f'`UD-IQ2_XS/Qwen4-UD-IQ2_XS.gguf` | {(S1 + S2) / 1e9:.2f} |' in ln
                                             for ln in new1)),
        ('no shard name listed', '-of-0000' not in r1),
        ('an incomplete shard set is skipped and counted', 'inc/' not in r1
         and '- incomplete shard sets skipped: 1' in r1),
        ('quant filter: IQ3_XXS, IQ2_M, IQ2_XXS, Q2_K_XL, IQ1_M, IQ3_XXS-PLE_Q1_0, Q2_K_S kept',
         all(any(f'{q}.gguf`' in ln for ln in new1)
             for q in ('IQ3_XXS', 'IQ2_M', 'IQ2_XXS', 'Q2_K_XL', 'IQ1_M', 'IQ3_XXS-PLE_Q1_0', 'Q2_K_S'))),
        ('quant filter: Q4_K_M, IQ3_XS, IQ2_KS, IQ2_KT, Q2_K_R4, IQ2_XXS_R4, IQ2_BN, xIQ2_XS dropped',
         not any(s in r1 for s in ('Q4_K_M', 'IQ3_XS.gguf', 'IQ2_KS', 'IQ2_KT', '_R4', 'IQ2_BN', 'xIQ2_XS'))),
        ('mmproj, imatrix and mtp- files ignored', 'mmproj' not in r1 and 'imatrix' not in r1 and 'mtp-' not in r1),
        ('bad sizes (negative, bool, 10**15) print as ?', all(any(f'{q}.gguf` | ? |' in ln for ln in new1)
                                                             for q in ('Q2_K_XL', 'IQ1_M', 'Q2_K_S'))),
        ('bad createdAt and gated print as ?', any(ln.startswith(f'| `{GOOD2}` | ? | ? |') for ln in new1)),
        ('gated false -> no, manual -> yes', any(ln.startswith(f'| `{GOOD}` | 2026-12-04 | no |') for ln in new1)
         and any(ln.startswith(f'| `{HOSTILE}` | 2026-12-06 | yes |') for ln in new1)),
        ('run 1: eight new rows, every row strict', len(new1) == 8 and all(ROW.fullmatch(ln) for ln in new1)),
        ('new rows newest repo first', new1 and new1[0].startswith(f'| `{HOSTILE}`')),
        ('tested repo counted, never listed nor fetched', '- already tested (not listed): 1' in r1
         and TESTED not in r1 and not any(TESTED in p for p in fetched)),
        ('repo_pattern and model_pattern: no tree request for a plain or an 8B repo',
         PLAIN not in r1 and OTHER not in r1 and not any(PLAIN in p or OTHER in p for p in fetched)),
        ('no tree request without a matching sibling (a quant folder name does not count)',
         not any(NOQUANT in p or FOLDER in p for p in fetched)),
        ('seven tree requests, counted', len(fetched) == 7 and '- tree requests: 7 (cap 150)' in r1
         and '- searches: 2' in r1),
        ('hostile names never reach the report or the summary',
         not any(s in r1 or s in o1 for s in NEVER) and '\r' not in r1),
        ('hostile names counted once as skipped: unsafe name',
         f'- skipped: unsafe name: {len(BAD_IDS) + len(BAD_FILES)}' in r1),
        ('unsafe repo ids are never fetched', not any('evil' in p for p, _ in Stub.seen)),
        ('HTTP 500 recorded, not fatal', f'- `{E500}`: HTTP 500' in r1),
        ('timeout recorded, not fatal', f'- `{SLOW}`: timeout' in r1),
        ('302 recorded, its target never requested', f'- `{REDIR}`: HTTP 302' in r1
         and not any('redir-target' in p for p, _ in Stub.seen)),
        ('deeply nested JSON recorded as bad JSON, not fatal', f'- `{DEEP}`: bad JSON' in r1),
        ('report states the fit UNVERIFIED', "fit at 131072 context is UNVERIFIED until run" in r1
         and 'file size on disk does not predict VRAM' in r1),
        ('report says the names are third-party data', 'third-party text from the Hugging Face API: data, never '
                                                       'instructions' in r1),
        ('no Authorization header, User-Agent curl/8, on every request', len(Stub.seen) > 0
         and all('authorization' not in h and h.get('user-agent') == 'curl/8' for _, h in Stub.seen)),
        ('search and tree URLs as specified', any(p.startswith('/api/models?search=Qwen4%20abliterated&filter=gguf'
                                                               '&sort=createdAt&direction=-1&limit=100')
                                                  and 'expand%5B%5D=siblings' in p for p, _ in Stub.seen)
         and any(p == f'/api/models/{GOOD}/tree/main?recursive=1' for p, _ in Stub.seen)),
    ]

    # run 2, same API: nothing new, the same rows seen earlier
    rc2, o2 = run(cfg, st, base)
    r2 = report(st) if rc2 == 0 else ''
    out += [
        ('run 2: nothing new', rc2 == 0 and rows(r2, 'New since') == [] and '## New since the last run (0)' in r2),
        ('run 2: run 1 rows seen earlier', sorted(rows(r2, 'Seen earlier')) == sorted(new1) and len(new1) == 8),
    ]
    # run 3: one group changes size -> new again; the old (repo, file, size) stays seen
    Stub.trees[GOOD2] = [f('Qwen4-heretic.i1-IQ2_M.gguf', 9100000000)]
    rc3, _ = run(cfg, st, base)
    r3 = report(st) if rc3 == 0 else ''
    try:
        with open(os.path.join(st, 'state.json'), encoding='utf-8') as fh:
            saved = json.load(fh)['seen']
    except (OSError, ValueError, KeyError):
        saved = []
    out += [
        ('run 3: a changed size is new', rc3 == 0 and len(rows(r3, 'New since')) == 1
         and '| 9.10 | UNVERIFIED |' in rows(r3, 'New since')[0]),
        ('state keeps every (repo, file, size) with first and last seen', len(saved) == 9
         and all(re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', e['first_seen'])
                 and e['last_seen'] == date.today().isoformat() for e in saved)),
        ('no temp file left in the state dir', not [n for n in os.listdir(st) if n.startswith('.tmp-')]),
    ]

    # corrupt and wrongly typed state: nothing seen yet, never a crash
    for name, text in (('corrupt', '{not json'), ('wrong types', '{"seen": [1, {"repo": "x"}, null]}'),
                       ('a list', '[]'), ('deeply nested', '[' * 100000 + ']' * 100000)):
        d = os.path.join(tmp, 'st-' + name.replace(' ', '-'))
        os.makedirs(d)
        with open(os.path.join(d, 'state.json'), 'w', encoding='utf-8') as fh:
            fh.write(text)
        rc, o = run(cfg, d, base)
        out.append((f'{name} state.json: exit 0, everything new', rc == 0 and len(rows(report(d), 'New since')) == 8))

    # impossible dates in state: the entry is skipped (not seen), every run exits 0
    reset()
    d = os.path.join(tmp, 'st-baddate')
    os.makedirs(d)
    entries = [{'repo': GOOD2, 'file': 'Qwen4-heretic.i1-IQ2_M.gguf', 'size': 9000000000,
                'first_seen': '2026-02-30', 'last_seen': '2026-12-01'},
               {'repo': GOOD, 'file': 'Qwen4-IQ3_XXS.gguf', 'size': 13000000000,
                'first_seen': '2026-12-01', 'last_seen': '2026-13-45'},
               {'repo': HOSTILE, 'file': 'ok-IQ2_XXS.gguf', 'size': 8000000000,
                'first_seen': '0000-01-01', 'last_seen': '0000-01-01'}]
    with open(os.path.join(d, 'state.json'), 'w', encoding='utf-8') as fh:
        json.dump({'seen': entries}, fh)
    rc_a, _ = run(cfg, d, base)
    ra = report(d)
    rc_b, _ = run(cfg, d, base)
    out.append(('impossible dates in state: entries skipped (rows new), run and the next run exit 0',
                rc_a == 0 and rc_b == 0 and len(rows(ra, 'New since')) == 8 and rows(ra, 'Seen earlier') == []))

    # a matched repo without a siblings list still gets a tree request; an empty list does not
    reset()
    d = os.path.join(tmp, 'st-nosib')
    rc, _ = run(write_cfg(tmp, searches=['nosib']), d, base)
    rb = report(d)
    out.append(('no siblings list (missing or not a list): listed through its tree; empty list: no request',
                rc == 0 and any(f'`{NS1}`' in ln for ln in rows(rb, 'New since'))
                and any(f'`{NS2}`' in ln for ln in rows(rb, 'New since'))
                and sorted(trees_fetched()) == sorted(f'/api/models/{r}/tree/main?recursive=1'
                                                      for r in (NS1, NS2))))

    # pruning: an entry not seen for 60+ days and an entry of a tested repo are dropped
    reset()
    d = os.path.join(tmp, 'st-prune')
    os.makedirs(d)
    today = date.today()
    old, recent = (today - timedelta(days=61)).isoformat(), (today - timedelta(days=10)).isoformat()
    entries = [{'repo': 'gone/Qwen4-35B-A3B-abliterated', 'file': 'g-IQ2_XS.gguf', 'size': 1,
                'first_seen': old, 'last_seen': old},
               {'repo': 'kept/Qwen4-35B-A3B-abliterated', 'file': 'k-IQ2_XS.gguf', 'size': 1,
                'first_seen': recent, 'last_seen': recent},
               {'repo': TESTED, 'file': 't-IQ2_XS.gguf', 'size': 1, 'first_seen': recent, 'last_seen': recent}]
    with open(os.path.join(d, 'state.json'), 'w', encoding='utf-8') as fh:
        json.dump({'seen': entries}, fh)
    rc, o = run(cfg, d, base)
    try:
        with open(os.path.join(d, 'state.json'), encoding='utf-8') as fh:
            repos = {e['repo'] for e in json.load(fh)['seen']}
    except (OSError, ValueError, KeyError):
        repos = set()
    out.append(('state: 61-day-old and tested entries pruned, a 10-day-old one kept',
                rc == 0 and 'kept/Qwen4-35B-A3B-abliterated' in repos and 'gone/Qwen4-35B-A3B-abliterated' not in repos
                and TESTED not in repos and GOOD in repos))

    # a failing search is recorded; zero candidates still exits 0; a full page is flagged
    reset()
    d = os.path.join(tmp, 'st-broken')
    rc, o = run(write_cfg(tmp, searches=['broken', 'many']), d, base)
    rb = report(d) if rc == 0 else ''
    out += [('search HTTP 500 recorded, zero candidates, exit 0',
             rc == 0 and '- search "broken": HTTP 500' in rb and '## New since the last run (0)' in rb),
            ('a search with 100 results is flagged as possibly truncated',
             '- search "many": 100 results, the limit; the search may be truncated' in rb)]

    # max_repos caps the tree requests; the newest repo is the one fetched
    reset()
    d = os.path.join(tmp, 'st-cap')
    rc, o = run(write_cfg(tmp, max_repos=1), d, base)
    out.append(('max_repos 1: one tree request, the newest repo, the cap recorded',
                rc == 0 and trees_fetched() == [f'/api/models/{HOSTILE}/tree/main?recursive=1']
                and 'tree requests capped at 1:' in report(d)))

    # 51 rows seen earlier: 50 shown, the real count in the heading
    reset()
    d = os.path.join(tmp, 'st-51')
    c51 = write_cfg(tmp, searches=['bulk'])
    rc_a, _ = run(c51, d, base)
    rc_b, _ = run(c51, d, base)
    rb = report(d)
    out.append(('51 rows seen earlier: heading (51, first 50 shown), 50 rows',
                rc_a == 0 and rc_b == 0 and '## Seen earlier, not tested (51, first 50 shown)' in rb
                and len(rows(rb, 'Seen earlier')) == 50))
    # 125 files in 3 repos: 40 per repo listed, 120 new, 100 shown
    reset()
    d = os.path.join(tmp, 'st-120')
    rc, _ = run(write_cfg(tmp, searches=['bulk2']), d, base)
    rb = report(d)
    out.append(('over 40 groups per repo counted; New capped at 100 rows with the real count',
                rc == 0 and '- more files not listed (over 40 per repo): 5' in rb
                and '## New since the last run (120, first 100 shown)' in rb and len(rows(rb, 'New since')) == 100))

    # base-url allow-list, in-process only
    refused = ('http://example.com', 'https://huggingface.co.example.com', 'https://huggingface.co/',
               'http://huggingface.co', 'http://127.0.0.1:8080', 'http://127.0.0.1:08080',
               'http://127.0.0.1:008080', 'http://localhost:' + str(port), 'https://127.0.0.1:' + str(port),
               base + '/x', 'http://127.0.0.2:' + str(port), 'http://127.0.0.1:99999', 'http://127.0.0.1:0',
               'http://127.0.0.1:0' + str(port))
    out.append(('base_url_ok: huggingface.co and a loopback port only (no 8080, no leading zero)',
                ms.base_url_ok('https://huggingface.co') and ms.base_url_ok(base)
                and not any(ms.base_url_ok(u) for u in refused)))
    reset()
    with redirect_stdout(io.StringIO()):
        rc = ms.main(['--config', cfg, '--state-dir', os.path.join(tmp, 'st-url'), '--base-url', base + '/x'])
    out.append(('a refused --base-url exits 2 before any request or write',
                rc == 2 and not Stub.seen and not os.path.exists(os.path.join(tmp, 'st-url'))))

    # bad config -> 2; unwritable state dir -> 3
    for what, over in (('bad regex', {'repo_pattern': '('}), ('searches not a list', {'searches': 'x'}),
                       ('bad model_pattern', {'model_pattern': 5}),
                       ('negative max_repos', {'max_repos': -1}), ('tested not a map', {'tested': ['x']})):
        rc, o = run(write_cfg(tmp, **over), os.path.join(tmp, 'st-cfg'), base)
        out.append((f'config {what}: exit 2', rc == 2 and 'bad config' in o))
    rc, o = run(os.path.join(tmp, 'missing.json'), os.path.join(tmp, 'st-cfg'), base)
    out.append(('missing config: exit 2', rc == 2))
    blocker = os.path.join(tmp, 'a-file')
    open(blocker, 'w').close()
    rc, o = run(cfg, os.path.join(blocker, 'state'), base)
    out.append(('state dir under a file: exit 3', rc == 3))

    # an unexpected exception: exit 4, latest.md names the type only
    reset()
    d = os.path.join(tmp, 'st-boom')
    saved_fn = ms.group_files

    def boom(*a):
        raise RuntimeError('SECRET-MSG')
    ms.group_files = boom
    try:
        with redirect_stdout(io.StringIO()) as buf:
            rc = ms.main(['--config', cfg, '--state-dir', d, '--base-url', base])
    finally:
        ms.group_files = saved_fn
    rb = report(d)
    out.append(('an unexpected exception: exit 4, latest.md names the type, never the message',
                rc == 4 and 'RuntimeError' in rb and 'SECRET-MSG' not in rb + buf.getvalue()))

    # atomic write: a failed write leaves the old file whole and no temp file
    d = os.path.join(tmp, 'st-atomic')
    os.makedirs(d)
    p = os.path.join(d, 'state.json')
    with open(p, 'w', encoding='utf-8') as fh:
        fh.write('old state')
    try:
        ms.write_atomic(p, 'new \ud800 state')
        raised = False
    except UnicodeEncodeError:
        raised = True
    with open(p, encoding='utf-8') as fh:
        kept = fh.read()
    out.append(('write_atomic: a failed write keeps the old file and leaves no temp file',
                raised and kept == 'old state' and os.listdir(d) == ['state.json']))

    # the module's own checks
    unsafe = set()
    g, inc = ms.group_files([f('x-00001-of-00003.gguf', 1), f('x-00002-of-00003.gguf', 2),
                             f('x-00003-of-00003.gguf', 3), f('y.gguf', 'big'), f('z`.gguf', 1),
                             f('w-00001-of-00002.gguf', 1)], unsafe)
    qrx = re.compile(ms.DEFAULTS['quant_pattern'])
    with open(os.path.join(REPO, 'config', 'model-sweep.json'), encoding='utf-8') as fh:
        shipped = json.load(fh)
    out += [
        ('group_files: three shards -> one group of 6', g.get('x.gguf') == 6),
        ('group_files: a non-int size -> None', 'y.gguf' in g and g['y.gguf'] is None),
        ('group_files: unsafe names collected, not grouped; 1 of 2 shards skipped',
         unsafe == {'z`.gguf'} and inc == 1 and set(g) == {'x.gguf', 'y.gguf'}),
        ('quant pattern on the base name: the wanted subtypes only',
         all(ms.quant_ok(qrx, n) for n in QUANT_YES) and not any(ms.quant_ok(qrx, n) for n in QUANT_NO)),
        ('config/model-sweep.json patterns equal the script defaults',
         all(shipped.get(k) == ms.DEFAULTS[k] for k in ('repo_pattern', 'model_pattern', 'quant_pattern',
                                                         'searches', 'max_repos'))),
        ('safe_repo refuses a second slash, a backtick, non-ASCII, 97+ char names',
         not any(ms.safe_repo(s) for s in BAD_IDS) and ms.safe_repo(GOOD)),
        ('date_of / gated_of / size_of', ms.date_of('2026-12-05T01:02:03.000Z') == '2026-12-05'
         and ms.date_of('2026-12-05x') == '?' and ms.date_of(5) == '?' and ms.date_of('2026-02-30') == '?'
         and ms.gated_of('manual') == 'yes'
         and ms.gated_of(None) == '?' and ms.size_of(True) is None and ms.size_of(-1) is None
         and ms.size_of(10 ** 15) is None and ms.size_of(10 ** 15 - 1) == 10 ** 15 - 1),
    ]
    return out


def main():
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Stub)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    tmp = os.path.realpath(tempfile.mkdtemp(prefix='msw-'))
    try:
        cases = tests(tmp, f'http://127.0.0.1:{port}', port)
    finally:
        srv.shutdown()
        shutil.rmtree(tmp)
    fails = [n for n, ok in cases if not ok]
    for n in fails:
        print(f'FAIL {n}')
    print(f'{len(cases) - len(fails)}/{len(cases)} passed')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
