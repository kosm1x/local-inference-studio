"""read-guard: PreToolUse hook (matcher Read) that denies a Read of lines already read since
the last compaction from a file that has not changed, and small slices of a file read many
times; the same script records what each Read returned (PostToolUse, matcher Read) and
starts a new stretch at compaction and at every session start (PreCompact, SessionStart).

Measured 2026-12-07/08 in the lis-web transcripts: Read results were 43-63 % of the tokens
added to context; one session made 376 Reads, 302 of one 1,000-line plan file, 234 of them
20 lines or fewer, and about a third of Read output repeated a range already read with no
edit between. loop-guard misses this: each slice has another offset and another result.

State per session (and per agent_id, so a subagent's reads never cover the main thread's)
and per file (the hash of its normalized absolute path): the line ranges the Reads of this
stretch returned, the file's line count and the number of Reads that returned text, kept
with the file's signature() (mtime_ns, size, st_ino, and st_ctime_ns on POSIX) when last
read. A different signature at the next Read or record drops that file's entry. A stretch
ends at PreCompact and at every SessionStart (startup, resume, clear, compact: the context
is new, compacted or not known to hold the text): all entries are dropped.
UNVERIFIED on Claude Code 2.1.318: that a subagent's hook input carries agent_id. Without
it a subagent's Reads share the main thread's entries, so lines either one read count as
read for both and a Read of them by the other is denied.
Ranges come from the PostToolUse tool_response, the object the transcripts store as the
Read result: {"type": "text", "file": {"startLine", "numLines", "totalLines", ...}}. Lines
startLine .. startLine + numLines - 1 were delivered (this also covers a whole-file Read cut
short by Read's token cap, truncatedByTokenCap). Any other type (image, pdf, notebook,
file_unchanged) or shape records nothing and counts nothing. A failed Read fires
PostToolUseFailure, which this hook is not registered for, so it records nothing either.
UNVERIFIED on Claude Code 2.1.318: that PostToolUse receives that object for Read.

Request (PreToolUse): lines max(offset, 1) .. that + limit - 1, limit DEFAULT_LIMIT when
absent (Read's default), cut at the file's recorded line count. A request starting past
that count, or with an offset or limit that is not a non-negative integer (limit >= 1), is
never denied.
Rule A, repeat: a request fully covered by the ranges of this stretch is denied, every
time, until the file changes or the stretch ends. The reason names the lines already in
context and points to Grep; while the file has lines no Read returned, it also names the
first of them and says that a Read of more than SLICE_MAX lines including one passes,
which holds: such a request is not covered, and its limit is above Rule B's.
Rule B, slicing: a file with more than SLICE_READS Reads in this stretch gets a request
with limit <= SLICE_MAX denied (read more than SLICE_MAX lines including the ones asked
for, WIDE_RANGE or more is better, or Grep). A request that is not fully covered and has
a larger or no limit always passes.
No reason promises that a later call will pass unless the rules above make it so.
Never denied: a path that is missing, not a regular file or cannot be stat'ed, SKIP_EXT
files, a call with a pages field, malformed input. Denied calls record nothing.

State: <tempdir>/lis-read-guard/<session_id lowercased>.json, written atomically under a
lock (as loop-guard: stale lock broken after LOCK_STALE_S, files older than 24 h pruned,
corrupt state discarded). Only path hashes, ranges, counts and file signatures are
stored, never file content. Any error gives no decision: no output, exit 0. Prints
nothing on PostToolUse, PreCompact and SessionStart (their stdout would reach the
summary or the context). Deterministic, stdlib only, run with `python -I`. ASCII only.
"""
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time

SLICE_READS = 12        # Reads of one file in a stretch; above this, small slices are denied
SLICE_MAX = 50          # a limit at or below this is a small slice
WIDE_RANGE = 200        # the range the Rule B reason asks for instead
DEFAULT_LIMIT = 2000    # Read's line limit when none is given
MAX_INPUT = 1_000_000   # stdin bytes; above this, no decision and no state change
MAX_AGE_S = 24 * 3600
LOCK_WAIT_S = 2.0
LOCK_STALE_S = 10.0
SKIP_EXT = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.pdf', '.ipynb'}
SESSION_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')
STATE_NAME = re.compile(r'[a-z0-9_-]{1,128}\.json(?:\.lock(?:\.\d+\.stale)?|\.\d+\.tmp)?')


def fresh():
    return {'files': {}}


def count(x):
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


def load(path):
    """The saved state, rebuilt from its known fields; missing or corrupt: a new stretch."""
    try:
        with open(path, 'r', encoding='ascii') as f:
            s = json.load(f)
        files = s['files']
        out = {}
        for k, e in files.items():
            if not (isinstance(e['m'], list) and len(e['m']) >= 2 and all(count(x) for x in e['m'])
                    and (e['t'] is None or count(e['t'])) and count(e['n'])
                    and isinstance(e['r'], list)
                    and all(isinstance(r, list) and len(r) == 2 and all(count(x) for x in r)
                            for r in e['r'])):
                return fresh()
            out[k] = {'m': e['m'], 't': e['t'], 'n': e['n'], 'r': e['r']}
        return {'files': out}
    except (OSError, ValueError, UnicodeDecodeError, TypeError, KeyError, AttributeError):
        return fresh()


def signature(st):
    """What marks a change: mtime_ns, size and st_ino (a file replaced by a rename gets a new
    one; on Windows the NTFS/ReFS file id), plus st_ctime_ns on POSIX only, where it is the
    inode change time (on Windows it is the creation time, which an edit does not move).
    A file system with unstable inode numbers only makes denials rarer."""
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    return sig if os.name == 'nt' else sig + (st.st_ctime_ns,)


def file_key(data, fp):
    """Hash of the normalized absolute path, scoped by agent_id (a subagent has its own
    context)."""
    if not os.path.isabs(fp):
        cwd = data.get('cwd')
        fp = os.path.join(cwd if isinstance(cwd, str) and cwd else os.getcwd(), fp)
    norm = os.path.normcase(os.path.normpath(fp))
    agent = data.get('agent_id')
    scope = agent if isinstance(agent, str) else ''
    return hashlib.sha256((scope + '\0' + norm).encode('utf-8', 'surrogatepass')).hexdigest()[:24]


def request(ti, total):
    """(start, end) of the lines a Read asks for, cut at total; None when unknown."""
    off, lim = ti.get('offset'), ti.get('limit')
    if off is not None and not count(off):
        return None
    if lim is not None and not (count(lim) and lim >= 1):
        return None
    start = max(off or 1, 1)
    end = start + (lim or DEFAULT_LIMIT) - 1
    if total is not None:
        if start > total:
            return None
        end = min(end, total)
    return start, end


def covered(ranges, start, end):
    """True when [start, end] lies inside the union of ranges (adjacent ranges join)."""
    for a, b in sorted(ranges):
        if a > start:
            return False
        if b >= start:
            start = b + 1
            if start > end:
                return True
    return False


def merge(ranges, a, b):
    out = []
    for x, y in sorted(ranges + [[a, b]]):
        if out and x <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], y)
        else:
            out.append([x, y])
    return out


def shown(ranges, start, end):
    """The recorded ranges that overlap [start, end], as text: 1-200, 400-450."""
    return ', '.join(f'{a}-{b}' for a, b in sorted(ranges) if a <= end and b >= start)


def first_gap(ranges, total):
    """(a, b): the first lines of 1..total no recorded range holds; None when all are."""
    nxt = 1
    for a, b in sorted(ranges):
        if a > nxt:
            return nxt, a - 1
        nxt = max(nxt, b + 1)
    return (nxt, total) if nxt <= total else None


def reason_repeat(fp, start, end, ranges, total):
    r = (f'read guard: lines {start}-{end} of {fp} are already in your context: since the last '
         f'compaction a Read returned lines {shown(ranges, start, end)} of this file, and the '
         'file has not changed since. Use that text instead of reading it again. Reads that ask '
         'only for lines already read are denied until the file changes or the context is '
         'compacted. '
         'If the text is no longer in your context, use Grep (output_mode content, with -C) '
         'for the lines you need')
    gap = first_gap(ranges, total)
    if gap is None:
        return r + '; every line of this file has been read.'
    return r + (f', or Read more than {SLICE_MAX} lines in one call that include lines not '
                f'read yet (the first are {gap[0]}-{gap[1]}).')


def reason_slice(fp, n):
    # Rule B is reached only by a request with a line no Read of this stretch returned, so
    # a wider Read that includes the requested lines is never a Rule A repeat.
    return (f'read guard: {fp} has been read {n} times with no change to it and no compaction '
            f'in between. Reads of {SLICE_MAX} lines or fewer of it are now denied. Read '
            f'more than {SLICE_MAX} lines in one call, including the lines you asked for (a '
            f'range of {WIDE_RANGE} or more is better; such a Read is not denied as a repeat), '
            'or use Grep to find the lines you need.')


def entry_for(state, key, st):
    """(state, the file's entry): a file that changed loses its entry (ranges and count); a
    file without one gets a new, unsaved one."""
    e = state['files'].get(key)
    if e is not None and e['m'] != list(st):
        state = dict(state, files={k: v for k, v in state['files'].items() if k != key})
        e = None
    return state, e or {'m': list(st), 't': None, 'n': 0, 'r': []}


def pre(state, key, st, fp, ti):
    """PreToolUse: returns (decision or None, new state); decision = ('deny', reason)."""
    state, e = entry_for(state, key, st)
    req = request(ti, e['t'])
    if req is None:
        return None, state
    start, end = req
    if covered(e['r'], start, end):
        return ('deny', reason_repeat(fp, start, end, e['r'], e['t'])), state
    lim = ti.get('limit')
    if e['n'] > SLICE_READS and lim is not None and lim <= SLICE_MAX:
        return ('deny', reason_slice(fp, e['n'])), state
    return None, state


def post(state, key, st, resp):
    """PostToolUse: record the lines a text Read returned. Returns the new state. The stat
    is taken now, after the Read: a change between the Read and this stat is credited to the
    text just recorded (a window of milliseconds; accepted)."""
    f = resp.get('file') if isinstance(resp, dict) and resp.get('type') == 'text' else None
    if not isinstance(f, dict):
        return state
    s0, num, total = f.get('startLine'), f.get('numLines'), f.get('totalLines')
    if not (count(s0) and count(num) and count(total)):
        return state
    state, e = entry_for(state, key, st)
    a = max(s0, 1)
    r = merge(e['r'], a, a + num - 1) if num else e['r']
    return dict(state, files={**state['files'], key: dict(e, t=total, n=e['n'] + 1, r=r)})


def real_dir(d):
    """True when d is a directory itself, not a symlink or junction, with no link in a parent."""
    try:
        st = os.lstat(d)
    except OSError:
        return False
    return (stat.S_ISDIR(st.st_mode) and not os.path.islink(d)
            and not getattr(st, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
            and os.path.normcase(os.path.realpath(d)) == os.path.normcase(os.path.abspath(d)))


def prune(d, now):
    try:
        names = os.listdir(d)
    except OSError:
        return
    for name in names:
        if not STATE_NAME.fullmatch(name):
            continue
        p = os.path.join(d, name)
        try:
            if name.endswith('.stale') or now - os.path.getmtime(p) > MAX_AGE_S:
                os.remove(p)
        except OSError:
            pass


def acquire(lock):
    end = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except (FileExistsError, PermissionError):
            try:
                if time.time() - os.path.getmtime(lock) > LOCK_STALE_S:
                    stale = f'{lock}.{os.getpid()}.stale'
                    os.rename(lock, stale)
                    os.remove(stale)
                    continue
            except OSError:
                pass
            if time.monotonic() > end:
                return False
            time.sleep(0.02)


def save(path, s):
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='ascii') as f:
        json.dump(s, f, separators=(',', ':'))
    os.replace(tmp, path)


def run(raw):
    """Returns a decision ('deny', reason) or None."""
    if len(raw) > MAX_INPUT:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict):
        return None
    ev = data.get('hook_event_name')
    sid = data.get('session_id')
    if not (isinstance(sid, str) and SESSION_RE.fullmatch(sid)):
        return None
    reset = ev in ('PreCompact', 'SessionStart')
    after = ev == 'PostToolUse'
    if not reset:
        if not (after or ev in (None, 'PreToolUse')) or data.get('tool_name') != 'Read':
            return None
        ti = data.get('tool_input')
        if not isinstance(ti, dict) or 'pages' in ti:
            return None
        fp = ti.get('file_path')
        if not (isinstance(fp, str) and fp) or os.path.splitext(fp)[1].lower() in SKIP_EXT:
            return None
        if after and 'tool_response' not in data:
            return None
        try:
            st = os.stat(fp if os.path.isabs(fp) else os.path.join(data.get('cwd') or '', fp))
        except (OSError, ValueError, TypeError):
            return None  # missing or unreadable: never denied
        if not stat.S_ISREG(st.st_mode):
            return None
        key, mt = file_key(data, fp), signature(st)
    d = os.path.join(tempfile.gettempdir(), 'lis-read-guard')
    os.makedirs(d, exist_ok=True)
    if not real_dir(d):
        return None
    prune(d, time.time())
    path = os.path.join(d, sid.lower() + '.json')
    lock = path + '.lock'
    if not acquire(lock):
        return None
    try:
        decision = None
        if reset:
            new = fresh()
        elif after:
            new = post(load(path), key, mt, data['tool_response'])
        else:
            decision, new = pre(load(path), key, mt, fp, ti)
        save(path, new)
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass
    return decision


def main():
    try:
        decision = run(sys.stdin.buffer.read(MAX_INPUT + 1))
    except Exception:  # never block a session on a guard bug: no decision
        return 0
    if decision:  # json.dumps escapes a non-ASCII path, so the output stays ASCII
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                                 'permissionDecision': decision[0],
                                                 'permissionDecisionReason': decision[1]}}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
