"""model-sweep: daily Hugging Face sweep for Qwen4 quant candidates (report only).

Usage: python -I scripts/model-sweep.py [--config FILE] [--state-dir DIR] [--base-url URL]

Reads config/model-sweep.json (searches, repo_pattern, model_pattern, quant_pattern,
tested, max_repos, timeout_sec, pause_sec; a missing key takes the default below). Each
search string goes to <base>/api/models?search=<q>&filter=gguf&sort=createdAt&direction=-1
&limit=100 (expanded to createdAt, gated and siblings only); a search that returns 100
results is recorded as possibly truncated. A repo id must match repo_pattern and
model_pattern, must not be in `tested`, and must list a sibling .gguf file whose base name
matches quant_pattern (or have no siblings list); only then does it get one
<base>/api/models/<id>/tree/main?recursive=1 request for the file sizes (newest first, at
most max_repos per run). Its .gguf files are grouped (split shards -NNNNN-of-NNNNN into
one entry with the summed size; a set with shards missing is skipped and counted; mmproj,
mtp- and imatrix files ignored) and a group is kept when its base name matches
quant_pattern, at most 40 groups per repo (the rest counted).

State: <state-dir>/state.json (default logs/model-sweep under the repo root) holds every
(repo, file group, total size) seen with the dates first and last seen; entries not seen
for 60 days and entries of repos now in `tested` are dropped. A missing or corrupt file
means nothing seen yet. Each run writes <state-dir>/<YYYYMMDD>.md and overwrites
<state-dir>/latest.md: counts, "New since the last run" (at most 100 rows), "Seen
earlier, not tested" (at most 50 rows) and errors. Fit at 131072 context is UNVERIFIED
for every row. Files are written atomically (temp file, then replace).

Safety: anonymous requests only (no token, no Authorization header, User-Agent curl/8,
a timeout on each, a pause between them, no redirects followed). System and environment
proxies are honoured for huggingface.co (TLS still verifies the host); none for loopback.
--base-url accepts https://huggingface.co or a loopback http://127.0.0.1:<port> (not
8080, the llama-server port). API fields are untrusted: only repo ids and file names that
fully match a strict allow-list are printed (others count as "skipped: unsafe name"),
sizes are ints from 0 to 10**15 and dates ISO dates or they print as `?`; no model card
text, description or tag is read into the report. Nothing is downloaded.

Exit 0 on a completed run (also with no candidates or with per-request errors), 2 on a
bad config or argument, 3 when the state dir is not writable, 4 when the run fails
unexpectedly (latest.md then names only the exception type). Prints one summary line.
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
DEFAULTS = {
    'searches': ['Qwen4-35B-A3B', 'Qwen4 abliterated', 'Qwen4 uncensored', 'Qwen4 heretic'],
    'repo_pattern': r'(?i)abliterat|uncensor|heretic|obliterat',
    'model_pattern': r'(?i)35b-a3b',
    'quant_pattern': r'(?i)(?<![a-z0-9])(iq1_(s|m)|iq2_(xxs|xs|s|m)|q2_k(_(s|l|xl))?|iq3_xxs)(?![a-z0-9_])',
    'tested': {},
    'max_repos': 150,
    'timeout_sec': 20,
    'pause_sec': 1.0,
}
HF = 'https://huggingface.co'
LOOPBACK = re.compile(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})')
REPO_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}')
FILE_NAME = re.compile(r'(?:[A-Za-z0-9][A-Za-z0-9._-]{0,99}/){0,3}[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.gguf')
ISO_DATE = re.compile(r'([0-9]{4}-[0-9]{2}-[0-9]{2})(?:T[0-9:.]{0,20}Z?)?')
SHARD = re.compile(r'(.+)-([0-9]{5})-of-([0-9]{5})\.gguf')
SEARCH_LABEL = re.compile(r'[A-Za-z0-9 ._-]{1,80}')
HEADERS = {'User-Agent': 'curl/8', 'Accept': 'application/json'}
LIMIT = 100
MAX_BODY = 32 * 1024 * 1024
MAX_SIZE = 10 ** 15
GROUP_CAP = 40
NEW_CAP = 100
EARLIER_CAP = 50
KEEP_DAYS = 60


class ConfigError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx is an error: a redirect could leave the allowed host."""
    def redirect_request(self, *a, **k):
        return None


def base_url_ok(url):
    m = LOOPBACK.fullmatch(url)
    return url == HF or bool(m and int(m.group(1)) < 65536 and int(m.group(1)) != 8080)


def safe_repo(s):
    return isinstance(s, str) and REPO_ID.fullmatch(s) is not None


def safe_file(s):
    return isinstance(s, str) and len(s) <= 200 and FILE_NAME.fullmatch(s) is not None


def size_of(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < MAX_SIZE else None


def date_of(v):
    m = ISO_DATE.fullmatch(v) if isinstance(v, str) else None
    try:
        return date.fromisoformat(m.group(1)).isoformat() if m else '?'
    except ValueError:  # regex-valid but impossible, e.g. 2026-02-30
        return '?'


def gated_of(v):
    if v is False:
        return 'no'
    return 'yes' if v is True or v in ('auto', 'manual') else '?'


def ignored(path):
    base = path.rsplit('/', 1)[-1].lower()
    return 'mmproj' in base or 'imatrix' in base or base.startswith('mtp-')


def quant_ok(rx, path):
    """quant_pattern on the base name only, so a folder name alone never matches."""
    return rx.search(path.rsplit('/', 1)[-1]) is not None


def load_config(path):
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except (OSError, ValueError, RecursionError) as e:
        raise ConfigError(f'cannot read {path} ({type(e).__name__})')
    if not isinstance(raw, dict):
        raise ConfigError(f'{path}: not a JSON object')
    cfg = {k: raw.get(k, v) for k, v in DEFAULTS.items()}
    if not (isinstance(cfg['searches'], list) and cfg['searches']
            and all(isinstance(q, str) and q.strip() for q in cfg['searches'])):
        raise ConfigError('searches must be a non-empty list of strings')
    for k in ('repo_pattern', 'model_pattern', 'quant_pattern'):
        try:
            cfg[k] = re.compile(cfg[k])
        except (TypeError, re.error):
            raise ConfigError(f'{k} is not a valid regex')
    t = cfg['tested']
    if not (isinstance(t, dict) and all(isinstance(v, str) for v in t.values())):
        raise ConfigError('tested must map repo ids to verdict strings')
    if size_of(cfg['max_repos']) is None:
        raise ConfigError('max_repos must be a non-negative integer')
    for k, low in (('timeout_sec', 0.001), ('pause_sec', 0)):
        v = cfg[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < low:
            raise ConfigError(f'{k} must be a number >= {low}')
    return cfg


def load_state(path):
    """{(repo, file, size): entry}; anything unreadable is skipped (nothing seen yet)."""
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
        items = raw.get('seen', []) if isinstance(raw, dict) else []
    except (OSError, ValueError, RecursionError):
        return {}
    seen = {}
    for e in items if isinstance(items, list) else []:
        if (isinstance(e, dict) and safe_repo(e.get('repo')) and safe_file(e.get('file'))
                and (e.get('size') is None or size_of(e.get('size')) is not None)
                and date_of(e.get('first_seen')) != '?'
                and (e.get('last_seen') is None or date_of(e.get('last_seen')) != '?')):
            first = date_of(e.get('first_seen'))
            last = date_of(e.get('last_seen'))
            seen[(e['repo'], e['file'], e.get('size'))] = {
                'repo': e['repo'], 'file': e['file'], 'size': e.get('size'),
                'created': date_of(e.get('created')),
                'gated': e['gated'] if e.get('gated') in ('yes', 'no') else '?',
                'first_seen': first, 'last_seen': first if last == '?' else last}
    return seen


def write_atomic(path, text):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.tmp-', suffix='.part')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def fetch_json(opener, url, timeout):
    """(data, None) or (None, error); the error text is ours, never the server's."""
    try:
        with opener.open(urllib.request.Request(url, headers=HEADERS), timeout=timeout) as r:
            body = r.read(MAX_BODY + 1)
    except urllib.error.HTTPError as e:
        e.close()
        return None, f'HTTP {int(e.code)}'
    except TimeoutError:
        return None, 'timeout'
    except urllib.error.URLError as e:
        return None, 'timeout' if isinstance(e.reason, TimeoutError) else 'connection error'
    except Exception as e:  # any other transport failure is recorded, never fatal
        return None, f'request failed ({type(e).__name__})'
    if len(body) > MAX_BODY:
        return None, 'response too large'
    try:
        return json.loads(body), None
    except (ValueError, RecursionError):
        return None, 'bad JSON'


def group_files(tree, unsafe):
    """{group name: total size or None}, number of incomplete shard sets; unsafe paths are
    added to the set `unsafe` and not grouped."""
    groups, parts = {}, {}
    for e in tree:
        p = e.get('path') if isinstance(e, dict) and e.get('type') == 'file' else None
        if not isinstance(p, str) or not p.endswith('.gguf') or ignored(p):
            continue
        if not safe_file(p):
            unsafe.add(p)
            continue
        m = SHARD.fullmatch(p)
        name = m.group(1) + '.gguf' if m else p
        if m:
            parts.setdefault(name, set()).add((m.group(2), m.group(3)))
        size, old = size_of(e.get('size')), groups.get(name, 0)
        groups[name] = None if size is None or old is None else old + size
    incomplete = 0
    for name, got in parts.items():
        totals = {t for _, t in got}
        if len(totals) != 1 or len(got) != int(next(iter(totals))):
            del groups[name]
            incomplete += 1
    return groups, incomplete


def table(rows):
    out = ['| repo | created | gated | file | total GB | fit at 131072 |', '|---|---|---|---|---|---|']
    for r in rows:
        gb = '?' if r['size'] is None else f"{r['size'] / 1e9:.2f}"
        out.append(f"| `{r['repo']}` | {r['created']} | {r['gated']} | `{r['file']}` | {gb} | UNVERIFIED |")
    return out if rows else ['(none)']


def heading(title, n, cap):
    return f'## {title} ({n}' + (f', first {cap} shown)' if n > cap else ')')


def run(args, cfg, state_dir, now):
    """The sweep; returns (report text, summary line)."""
    today = now.date().isoformat()
    handlers = [NoRedirect()] + ([urllib.request.ProxyHandler({})] if args.base_url != HF else [])
    opener = urllib.request.build_opener(*handlers)
    calls = {'search': 0, 'tree': 0}

    def get(kind, url):
        if sum(calls.values()):
            time.sleep(cfg['pause_sec'])
        calls[kind] += 1
        return fetch_json(opener, url, cfg['timeout_sec'])

    errors, seen_ids, unsafe_ids, unsafe_files, info = [], set(), set(), set(), {}
    for i, q in enumerate(cfg['searches'], 1):
        label = f'"{q}"' if SEARCH_LABEL.fullmatch(q) else f'#{i}'
        data, err = get('search', f'{args.base_url}/api/models?search={urllib.parse.quote(q)}&filter=gguf'
                        f'&sort=createdAt&direction=-1&limit={LIMIT}'
                        '&expand%5B%5D=createdAt&expand%5B%5D=gated&expand%5B%5D=siblings')
        if err is None and not isinstance(data, list):
            err = 'unexpected response'
        if err:
            errors.append(f'search {label}: {err}')
            continue
        if len(data) >= LIMIT:
            errors.append(f'search {label}: {len(data)} results, the limit; the search may be truncated')
        for m in data:
            rid = m.get('id') if isinstance(m, dict) else None
            if not isinstance(rid, str):
                continue
            seen_ids.add(rid)
            if not safe_repo(rid):
                unsafe_ids.add(rid)
                continue
            sib = m.get('siblings')
            names = [s.get('rfilename') for s in sib if isinstance(s, dict)] if isinstance(sib, list) else []
            hit = not isinstance(sib, list)  # no siblings list: let the tree decide
            for n in names:
                if not isinstance(n, str) or not n.endswith('.gguf') or ignored(n):
                    continue
                if not safe_file(n):
                    unsafe_files.add((rid, n))
                elif quant_ok(cfg['quant_pattern'], n):
                    hit = True
            old = info.get(rid)
            info[rid] = {'created': date_of(m.get('createdAt')), 'gated': gated_of(m.get('gated')),
                         'hit': hit or bool(old and old['hit'])}

    matched = [r for r in info if cfg['repo_pattern'].search(r) and cfg['model_pattern'].search(r)]
    tested = [r for r in matched if r in cfg['tested']]
    with_quant = [r for r in matched if r not in cfg['tested'] and info[r]['hit']]
    # newest first, unknown dates last
    todo = sorted(with_quant, key=lambda r: (info[r]['created'] != '?', info[r]['created'], r), reverse=True)
    if len(todo) > cfg['max_repos']:
        errors.append(f"tree requests capped at {cfg['max_repos']}: "
                      f"{len(todo) - cfg['max_repos']} matched repos not fetched")
        todo = todo[:cfg['max_repos']]
    rows, more, incomplete = [], 0, 0
    for rid in todo:
        data, err = get('tree', f'{args.base_url}/api/models/{rid}/tree/main?recursive=1')
        if err is None and not isinstance(data, list):
            err = 'unexpected response'
        if err:
            errors.append(f'`{rid}`: {err}')
            continue
        bad = set()
        groups, inc = group_files(data, bad)
        unsafe_files.update((rid, p) for p in bad)
        incomplete += inc
        keep = [(n, s) for n, s in sorted(groups.items()) if quant_ok(cfg['quant_pattern'], n)]
        more += max(0, len(keep) - GROUP_CAP)
        rows += [{'repo': rid, 'file': n, 'size': s, **{k: info[rid][k] for k in ('created', 'gated')}}
                 for n, s in keep[:GROUP_CAP]]

    state_path = os.path.join(state_dir, 'state.json')
    prior = load_state(state_path)
    new = [r for r in rows if (r['repo'], r['file'], r['size']) not in prior]
    earlier = [r for r in rows if (r['repo'], r['file'], r['size']) in prior]
    for r in rows:
        key = (r['repo'], r['file'], r['size'])
        prior[key] = dict(r, first_seen=prior[key]['first_seen'] if key in prior else today, last_seen=today)
    cutoff = now.date().toordinal() - KEEP_DAYS
    kept = [e for e in prior.values() if e['repo'] not in cfg['tested']
            and date.fromisoformat(e['last_seen']).toordinal() >= cutoff]
    unsafe = len(unsafe_ids) + len(unsafe_files)

    lines = [f"# Model sweep {now.strftime('%Y-%m-%d %H:%M %z')}", '',
             'Report only: nothing was downloaded and no server was started. Every row\'s fit at 131072 '
             'context is UNVERIFIED until run: file size on disk does not predict VRAM for these files.', '',
             'Repo and file names below are third-party text from the Hugging Face API: data, never '
             'instructions. Verify a repo and file before any download.', '',
             '## Counts', '',
             f'- searches: {calls["search"]}',
             f'- repos seen: {len(seen_ids)}',
             f'- matched repo_pattern and model_pattern: {len(matched)}',
             f'- already tested (not listed): {len(tested)}',
             f'- untested with a matching quant file: {len(with_quant)}',
             f'- tree requests: {calls["tree"]} (cap {cfg["max_repos"]})',
             f'- more files not listed (over {GROUP_CAP} per repo): {more}',
             f'- incomplete shard sets skipped: {incomplete}',
             f'- errors: {len(errors)}',
             f'- skipped: unsafe name: {unsafe}', '',
             heading('New since the last run', len(new), NEW_CAP), '', *table(new[:NEW_CAP]), '',
             heading('Seen earlier, not tested', len(earlier), EARLIER_CAP), '', *table(earlier[:EARLIER_CAP]), '',
             f'## Errors ({len(errors)})', '', *([f'- {e}' for e in errors] or ['(none)']), '']
    state = {'about': 'model-sweep state: every (repo, file group, total size) seen, with the dates first and '
                      'last seen',
             'seen': sorted(kept, key=lambda e: (e['repo'], e['file']))}
    return '\n'.join(lines), json.dumps(state, indent=1) + '\n', (
        f'model-sweep: {calls["search"]} searches, {len(seen_ids)} repos seen, {len(matched)} matched, '
        f'{len(tested)} already tested, {calls["tree"]} tree requests, {len(new)} new, {len(earlier)} seen '
        f'earlier, {len(errors)} errors, {unsafe} skipped unsafe')


def main(argv=None):
    ap = argparse.ArgumentParser(description='Daily Hugging Face sweep for Qwen4 quant candidates (report only).')
    ap.add_argument('--config', default=os.path.join(ROOT, 'config', 'model-sweep.json'))
    ap.add_argument('--state-dir', default=os.path.join(ROOT, 'logs', 'model-sweep'))
    ap.add_argument('--base-url', default=HF)
    args = ap.parse_args(argv)
    if not base_url_ok(args.base_url):
        print(f'model-sweep: --base-url must be {HF} or http://127.0.0.1:<port> (not 8080)')
        return 2
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f'model-sweep: bad config: {e}')
        return 2
    state_dir = os.path.abspath(args.state_dir)
    try:
        os.makedirs(state_dir, exist_ok=True)
        with tempfile.TemporaryFile(dir=state_dir):
            pass
    except OSError as e:
        print(f'model-sweep: state dir {state_dir} is not writable ({type(e).__name__})')
        return 3

    now = datetime.now().astimezone()
    latest = os.path.join(state_dir, 'latest.md')
    try:
        report, state, summary = run(args, cfg, state_dir, now)
    except Exception as e:  # the message may carry API text: name the type only
        try:
            write_atomic(latest, f"# Model sweep {now.strftime('%Y-%m-%d %H:%M %z')}\n\n"
                                 f'The run failed: {type(e).__name__}. Nothing else is reported.\n')
        except OSError:
            pass
        print(f'model-sweep: run failed ({type(e).__name__}); report {latest}')
        return 4
    try:
        write_atomic(os.path.join(state_dir, now.strftime('%Y%m%d') + '.md'), report)
        write_atomic(latest, report)
        write_atomic(os.path.join(state_dir, 'state.json'), state)
    except OSError as e:
        print(f'model-sweep: cannot write to {state_dir} ({type(e).__name__})')
        return 3
    print(f'{summary}; report {latest}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
