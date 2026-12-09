"""Unit tests for scripts/hooks/read-guard.py. Run: python -I scripts/hooks/tests/read-guard_test.py [hook]

Exit 0 = all pass. The optional argument is a hook file to test instead of the default
(used to prove that file mutants go red; the SLICE_READS, SLICE_MAX and DEFAULT_LIMIT
mutants are pinned in-suite below). End-to-end cases run the hook as Claude
Code does (stdin JSON, python -I) with TEMP/TMP/TMPDIR pointed at a throwaway directory, so
no real session state is touched.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, '..', 'read-guard.py')
spec = importlib.util.spec_from_file_location('read_guard', HOOK)
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

CHECKS = [0]
# Wording that would promise a later call: read-guard's reasons must hold none of it, and no
# text of read-guard.py may mention a retry at all.
PROMISE_RE = re.compile(r'retry|will be allowed|will pass|repeat this exact|try again|\bonce\b',
                        re.I)
ST = (1000, 300, 7)   # the file's signature in the pure cases: (mtime_ns, size, st_ino)


def ti(off=None, lim=None):
    t = {'file_path': '/w/plan.md'}
    if off is not None:
        t['offset'] = off
    if lim is not None:
        t['limit'] = lim
    return t


def text(start, num, total):
    return {'type': 'text', 'file': {'filePath': '/w/plan.md', 'content': 'x', 'startLine': start,
                                     'numLines': num, 'totalLines': total}}


def run_ops(ops, total=300):
    """Feed ops through the pure rule. ('r', off, lim): PreToolUse, and when it passes a
    PostToolUse with what Read would return from a file of `total` lines. ('k', key) picks
    the file, ('c',) changes the file (mtime), ('s',) changes its size, ('i',) its st_ino,
    ('z',) ends the stretch, ('x', off, lim) is a PreToolUse only (another hook denied the
    call, so it never ran). Returns the decision kinds of the 'r' and 'x' ops."""
    s, out, st, key = g.fresh(), [], ST, 'k'
    for op in ops:
        if op[0] == 'k':
            key = op[1]
        elif op[0] == 'c':
            st = (st[0] + 1,) + st[1:]
        elif op[0] == 's':
            st = (st[0], st[1] + 1, st[2])
        elif op[0] == 'i':
            st = (st[0], st[1], st[2] + 1)
        elif op[0] == 'z':
            s = g.fresh()
        else:
            _, off, lim = op
            d, s = g.pre(s, key, st, '/w/plan.md', dict(ti(off, lim), file_path=f'/w/{key}'))
            out.append(d[0] if d else None)
            if not d and op[0] == 'r':
                start = max(off or 1, 1)
                num = max(0, min(total, start + (lim or 2000) - 1) - start + 1)
                s = g.post(s, key, st, text(start, num, total))
    return out


def R(off=None, lim=None):
    return ('r', off, lim)


def X(off=None, lim=None):
    return ('x', off, lim)


def core(fail):
    def want(name, got, exp):
        CHECKS[0] += 1
        if got != exp:
            fail(f'{name}: want {exp} got {got}')

    # Rule A: repeat of a fully covered range
    want('first whole read passes, the repeat is denied', run_ops([R(), R()]), [None, 'deny'])
    want('a covered Read is denied every time', run_ops([R()] * 5),
         [None, 'deny', 'deny', 'deny', 'deny'])
    want('a Read another hook denied records nothing', run_ops([X(), R(), R()]),
         [None, None, 'deny'])
    want('the last line of a read range is covered', run_ops([R(1, 10), R(10, 1)]), [None, 'deny'])
    want('unmerged adjacent ranges join', (g.covered([[11, 20], [1, 10]], 1, 20),
                                          g.covered([[1, 10], [12, 20]], 1, 20)), (True, False))
    s = g.post(g.fresh(), 'k', ST, text(1, 300, 300))
    want('a denial leaves the state as it was', g.pre(s, 'k', ST, 'f', ti())[1], s)
    want('a sub-range of a whole read is denied', run_ops([R(), R(100, 20)]), [None, 'deny'])
    want('a range read twice is denied', run_ops([R(10, 20), R(10, 20)]), [None, 'deny'])
    want('a sub-range of a read range is denied', run_ops([R(10, 50), R(20, 10)]), [None, 'deny'])
    want('a partly new range passes (overlap is not coverage)',
         run_ops([R(1, 100), R(50, 100)]), [None, None])
    want('a range one line past the read passes', run_ops([R(1, 100), R(2, 100)]), [None, None])
    want('a range one line before the read passes', run_ops([R(10, 100), R(9, 10)]), [None, None])
    want('adjacent reads join: a range across them is denied',
         run_ops([R(1, 100), R(101, 100), R(50, 100)]), [None, None, 'deny'])
    want('a gap between reads: a range across it passes',
         run_ops([R(1, 100), R(102, 100), R(50, 100)]), [None, None, None])
    want('offset 0 and offset 1 are line 1', run_ops([R(0, 10), R(1, 10)]), [None, 'deny'])
    # the whole-file read and Read's default limit
    want('a read with offset only covers 2000 lines from there',
         run_ops([R(1), R(1500, 400)], total=5000), [None, 'deny'])
    want('past the default limit is new', run_ops([R(), R(1990, 20)], total=5000), [None, None])
    want('a whole read of a long file, repeated, is denied', run_ops([R(), R()], total=5000),
         [None, 'deny'])
    want('an offset-only read asks for 2000 lines', run_ops([R(2001, 1999), R(2001)], total=5000),
         [None, None])
    want('a range past the end of a read file is cut to its length',
         run_ops([R(), R(250, 100)]), [None, 'deny'])
    want('a range starting past the end of the file passes', run_ops([R(), R(400, 10)]),
         [None, None])
    # file changes
    want('a changed mtime clears the ranges', run_ops([R(), ('c',), R()]), [None, None])
    want('a changed size clears the ranges', run_ops([R(), ('s',), R()]), [None, None])
    want('a changed st_ino clears the ranges', run_ops([R(), ('i',), R()]), [None, None])
    want('a changed file is read again, then the repeat is denied again',
         run_ops([R(), R(), ('c',), R(), R()]), [None, 'deny', None, 'deny'])
    want('another file is not covered', run_ops([R(), ('k', 'k2'), R()]), [None, None])
    # the stretch
    want('the end of a stretch clears everything', run_ops([R(), ('z',), R()]), [None, None])
    # Rule B: slicing
    slices = [R(1 + 20 * i, 20) for i in range(14)]
    want('12 slices pass and so does the 13th', run_ops(slices[:13], total=1000), [None] * 13)
    want('after 13 reads a 14th slice is denied', run_ops(slices, total=1000), [None] * 13 + ['deny'])
    want('after 13 reads a 51-line range passes', run_ops(slices[:13] + [R(500, 51)], total=1000),
         [None] * 14)
    want('after 13 reads a 50-line range is denied',
         run_ops(slices[:13] + [R(500, 50)], total=1000), [None] * 13 + ['deny'])
    want('after 13 reads a whole read passes', run_ops(slices[:13] + [R()], total=1000),
         [None] * 14)
    want('a slice denial is repeated',
         run_ops(slices[:13] + [R(500, 20), R(500, 20)], total=1000), [None] * 13 + ['deny'] * 2)
    want('a file change restarts the count', run_ops(slices[:13] + [('c',), R(500, 20)], total=1000),
         [None] * 14)
    want('the end of a stretch restarts the count',
         run_ops(slices[:13] + [('z',), R(500, 20)], total=1000), [None] * 14)
    want('after 13 reads a slice starting past the end of the file passes',
         run_ops(slices[:13] + [R(1001, 20)], total=1000), [None] * 14)
    # unknown requests are never denied
    for bad in ({'offset': -5}, {'limit': 0}, {'offset': '10'}, {'limit': 2.0}, {'offset': True}):
        s = g.fresh()
        _, s = g.pre(s, 'k', ST, 'f', ti())
        s = g.post(s, 'k', ST, text(1, 300, 300))
        d, _ = g.pre(s, 'k', ST, 'f', dict(ti(), **bad))
        want(f'unknown request {bad} passes', d, None)
    # what is recorded
    s = g.post(g.fresh(), 'k', ST, text(1, 681, 915))  # a whole read cut by the token cap
    want('a read cut short covers only the lines it returned',
         [g.pre(s, 'k', ST, 'f', ti())[0], g.pre(s, 'k', ST, 'f', ti(600, 50))[0] is not None],
         [None, True])
    for resp in ({'type': 'image', 'file': {'startLine': 1, 'numLines': 9, 'totalLines': 9}},
                 {'type': 'file_unchanged', 'file': {'filePath': 'x'}}, {'type': 'text'},
                 {'type': 'text', 'file': {'startLine': '1', 'numLines': 9, 'totalLines': 9}},
                 'text', None, []):
        want(f'response {resp!r} records nothing', g.post(g.fresh(), 'k', ST, resp), g.fresh())
    s = g.post(g.post(g.fresh(), 'k', ST, text(1, 100, 900)), 'k', ST, text(101, 100, 900))
    want('adjacent reads are stored as one range', s['files']['k']['r'], [[1, 200]])
    want('a response at startLine 0 is line 1', g.post(g.fresh(), 'k', ST, text(0, 10, 300))
         ['files']['k']['r'], [[1, 10]])
    e0 = g.post(g.fresh(), 'k', ST, text(1, 0, 0))['files']['k']
    want('an empty read counts but covers nothing', (e0['n'], e0['r']), (1, []))
    # first_gap: the lines the Rule A reason names as not read yet
    for rs, tot, exp in (([[1, 10], [20, 30]], 40, (11, 19)), ([[1, 40]], 40, None),
                         ([[5, 40]], 40, (1, 4)), ([[1, 10]], 40, (11, 40)),
                         ([[20, 30], [1, 25]], 40, (31, 40)), ([[1, 40], [5, 10]], 50, (41, 50)),
                         ([], 7, (1, 7)), ([], 0, None)):
        want(f'first_gap({rs}, {tot})', g.first_gap(rs, tot), exp)
    # the Rule A advice holds: a Read of more than SLICE_MAX lines from the first unread line
    # passes, even after many Reads of the file
    for rs, tot in (([[1, 300]], 900), ([[1, 10], [12, 300]], 300), ([[50, 300]], 300),
                    ([[1, 299]], 300)):
        s = {'files': {'k': {'m': list(ST), 't': tot, 'n': 40, 'r': rs}}}
        d, _ = g.pre(s, 'k', ST, 'f', ti(rs[0][0], 1))
        gap = g.first_gap(rs, tot)
        m = re.search(r'the first are (\d+)-(\d+)', d[1] if d else '')
        want(f'{rs}/{tot}: the reason names the first unread lines',
             (m.group(1), m.group(2)) if m else None, (str(gap[0]), str(gap[1])))
        want(f'{rs}/{tot}: a Read of {g.SLICE_MAX + 1} lines from there passes',
             g.pre(s, 'k', ST, 'f', ti(gap[0], g.SLICE_MAX + 1))[0], None)
    # wording
    texts = []
    s = g.post(g.fresh(), 'k', ST, text(1, 300, 900))
    d1, s = g.pre(s, 'k', ST, '/w/plan.md', ti(10, 20))
    r1 = d1[1] if d1 else ''
    common = ('Reads that ask only for lines already read are denied until the file changes or '
              'the context is compacted. If the text is no longer in your context, use Grep '
              '(output_mode content, with -C) for the lines you need')
    CHECKS[0] += 1
    if not (r1.startswith('read guard: lines 10-29 of /w/plan.md') and 'lines 1-300' in r1
            and r1.endswith(common + ', or Read more than 50 lines in one call that include '
                            'lines not read yet (the first are 301-900).') and r1.isascii()):
        fail(f'repeat reason wording, lines not read yet: {r1!r}')
    s = g.post(g.fresh(), 'k', ST, text(1, 300, 300))
    d2, _ = g.pre(s, 'k', ST, '/w/plan.md', ti(10, 20))
    r2 = d2[1] if d2 else ''
    CHECKS[0] += 1
    if not (r2.startswith('read guard: lines 10-29 of /w/plan.md') and 'lines 1-300' in r2
            and r2.endswith(common + '; every line of this file has been read.')
            and 'Read more than' not in r2 and r2.isascii()):
        fail(f'repeat reason wording, whole file read: {r2!r}')
    s = g.fresh()
    for op in slices[:13]:
        _, s = g.pre(s, 'k', ST, 'p', ti(op[1], op[2]))
        s = g.post(s, 'k', ST, text(op[1], 20, 1000))
    d3, _ = g.pre(s, 'k', ST, '/w/plan.md', ti(900, 20))
    r3 = d3[1] if d3 else ''
    CHECKS[0] += 1
    if not (r3.startswith('read guard: /w/plan.md has been read 13 times with no change to it '
                          'and no compaction in between. ')
            and 'Reads of 50 lines or fewer' in r3 and 'Read more than 50 lines in one call' in r3
            and 'including the lines you asked for' in r3 and '200 or more' in r3
            and 'whole' not in r3 and 'Grep' in r3 and r3.isascii()):
        fail(f'slice reason wording: {r3!r}')
    # 13 Reads of 100 lines, then a 30-line Read: the reason states nothing false about them
    s = g.fresh()
    for i in range(13):
        s = g.post(s, 'k', ST, text(1 + 100 * i, 100, 2000))
    d4, _ = g.pre(s, 'k', ST, '/w/plan.md', ti(1500, 30))
    r4 = d4[1] if d4 else ''
    want('13 Reads of 100 lines, then 30: denied with the count and no claim about slices',
         (r4.startswith('read guard: /w/plan.md has been read 13 times with no change'),
          re.findall(r'slice|most of|since the last', r4)), (True, []))
    for r in (r1, r2, r3, r4):
        want(f'no promise of a later call in {r[:40]!r}', PROMISE_RE.findall(r), [])
    want('read-guard.py never mentions a retry',
         re.findall(r'retry|retries', open(HOOK, encoding='ascii').read(), re.I), [])


def e2e(fail):
    """The hook as Claude Code runs it."""
    with tempfile.TemporaryDirectory() as t:
        env = dict(os.environ, TEMP=t, TMP=t, TMPDIR=t)
        sd = os.path.join(t, 'lis-read-guard')
        work = os.path.join(t, 'work')
        os.makedirs(os.path.join(work, 'sub'))
        f = os.path.join(work, 'plan.md')
        with open(f, 'w') as fh:
            fh.write('line\n' * 300)

        def hook(p, raw=None):
            r = subprocess.run([sys.executable, '-I', HOOK],
                               input=raw if raw is not None else json.dumps(p).encode(),
                               capture_output=True, env=env, timeout=20)
            return r.returncode, r.stdout.decode('ascii', 'replace').strip()

        def read(sid, tin, resp=None, agent=None):
            """PreToolUse, then PostToolUse with resp when it passed. Returns the PreToolUse
            output."""
            p = {'session_id': sid, 'cwd': work, 'hook_event_name': 'PreToolUse',
                 'tool_name': 'Read', 'tool_input': tin}
            if agent:
                p['agent_id'] = agent
            rc, out = hook(p)
            if rc == 0 and not out and resp is not None:
                hook(dict(p, hook_event_name='PostToolUse', tool_response=resp))
            return out

        def want(name, got, exp):
            CHECKS[0] += 1
            if got != exp:
                fail(f'e2e {name}: want {exp!r} got {got!r}')

        whole = text(1, 300, 300)
        want('first read: no output', read('s1', {'file_path': f}, whole), '')
        out = read('s1', {'file_path': f}, whole)
        d = json.loads(out) if out else {}
        h = d.get('hookSpecificOutput', {})
        want('repeat: the loop-guard deny shape', (set(d), set(h), h.get('hookEventName'),
                                                   h.get('permissionDecision')),
             ({'hookSpecificOutput'}, {'hookEventName', 'permissionDecision',
                                       'permissionDecisionReason'}, 'PreToolUse', 'deny'))
        want('repeat reason is ASCII and names the lines', out.isascii()
             and 'lines 1-300' in h.get('permissionDecisionReason', ''), True)
        want('the identical Read is denied again', bool(read('s1', {'file_path': f}, whole)), True)
        pq = {'session_id': 'tr', 'cwd': work, 'hook_event_name': 'PreToolUse',
              'tool_name': 'Read', 'tool_input': {'file_path': f}}
        hook(pq)
        want('PostToolUse with no tool_response: no output',
             hook(dict(pq, hook_event_name='PostToolUse')), (0, ''))
        want('and it records nothing', hook(pq), (0, ''))
        want('a relative path with cwd is the same file',
             bool(read('s1', {'file_path': 'plan.md', 'offset': 5, 'limit': 5})), True)
        want('a subagent has its own record', read('s1', {'file_path': f}, whole, agent='a1'), '')
        text_state = open(os.path.join(sd, 's1.json'), encoding='ascii').read()
        want('the state holds no path or content', 'plan' in text_state or 'line' in text_state,
             False)
        # PreCompact and every SessionStart end the stretch
        for i, ev in enumerate(({'hook_event_name': 'PreCompact', 'trigger': 'auto'},
                                {'hook_event_name': 'SessionStart', 'source': 'compact'},
                                {'hook_event_name': 'SessionStart', 'source': 'startup'},
                                {'hook_event_name': 'SessionStart', 'source': 'resume'},
                                {'hook_event_name': 'SessionStart', 'source': 'clear'},
                                {'hook_event_name': 'SessionStart'})):
            sid, name = f'c{i}', f'{ev["hook_event_name"]} {ev.get("source", "")}'
            read(sid, {'file_path': f}, whole)
            rc, out = hook(dict(ev, session_id=sid, cwd=work))
            want(f'{name}: no output, exit 0', (rc, out), (0, ''))
            want(f'{name}: a read after it passes', read(sid, {'file_path': f}, whole), '')
        read('c9', {'file_path': f}, whole)
        for ev in ({'hook_event_name': 'PostCompact', 'trigger': 'auto'},
                   {'hook_event_name': 'UserPromptSubmit', 'prompt': 'x'},
                   {'hook_event_name': 'Stop'}):
            hook(dict(ev, session_id='c9', cwd=work))
        want('other events do not end the stretch', bool(read('c9', {'file_path': f})), True)
        # a file replaced by a rename, same size and mtime: a new st_ino
        read('i1', {'file_path': f}, whole)
        st0 = os.stat(f)
        with open(f + '.new', 'wb') as fh:
            fh.write(open(f, 'rb').read())
        os.utime(f + '.new', ns=(st0.st_atime_ns, st0.st_mtime_ns))
        os.replace(f + '.new', f)
        st1 = os.stat(f)
        want('replaced file: same size and mtime, new st_ino',
             (st1.st_size, st1.st_mtime_ns, st1.st_ino != st0.st_ino),
             (st0.st_size, st0.st_mtime_ns, True))
        want('a file replaced by a rename passes', read('i1', {'file_path': f}, whole), '')
        # bytes added with the mtime put back: same mtime and st_ino, another size
        read('z1', {'file_path': f}, whole)
        st0 = os.stat(f)
        with open(f, 'ab') as fh:
            fh.write(b'x')
        os.utime(f, ns=(st0.st_atime_ns, st0.st_mtime_ns))
        st1 = os.stat(f)
        want('appended file: same mtime and st_ino, new size',
             (st1.st_mtime_ns, st1.st_ino, st1.st_size), (st0.st_mtime_ns, st0.st_ino, st0.st_size + 1))
        want('a file whose size alone changed passes', read('z1', {'file_path': f}, whole), '')
        # a changed file
        read('m1', {'file_path': f}, whole)
        with open(f, 'a') as fh:
            fh.write('more\n')
        want('a changed file passes', read('m1', {'file_path': f}, text(1, 301, 301)), '')
        f2 = os.path.join(work, 'tail.md')
        with open(f2, 'w') as fh:
            fh.write('line\n' * 20)
        read('m2', {'file_path': f2}, text(1, 20, 20))
        want('a Read starting past the end of a read file passes',
             read('m2', {'file_path': f2, 'offset': 21, 'limit': 5}), '')
        # never denied
        png, pdf = os.path.join(work, 'a.png'), os.path.join(work, 'a.pdf')
        for n in (png, pdf):
            with open(n, 'wb') as fh:
                fh.write(b'\x89PNG')
        for name, tin in (('a missing file', {'file_path': os.path.join(work, 'nope.md')}),
                          ('a directory', {'file_path': os.path.join(work, 'sub')}),
                          ('an image', {'file_path': png}),
                          ('a pdf', {'file_path': pdf}),
                          ('a pages field', {'file_path': f, 'pages': '1-2'})):
            read('n1', tin, whole)
            want(f'{name}: never denied', read('n1', tin, whole), '')
        for name, raw in (('not JSON', b'{oops'), ('a list', b'[]'),
                          ('no session', json.dumps({'tool_name': 'Read',
                                                     'tool_input': {'file_path': f}}).encode()),
                          ('a bad session id', json.dumps({'session_id': '../x', 'tool_name': 'Read',
                                                           'tool_input': {'file_path': f}}).encode()),
                          ('no tool_input', json.dumps({'session_id': 'n2',
                                                        'tool_name': 'Read'}).encode()),
                          ('over MAX_INPUT', b' ' * (g.MAX_INPUT + 5))):
            want(f'{name}: no output, exit 0', hook(None, raw=raw), (0, ''))
        read('b1', {'file_path': f}, whole)
        want('another tool is not judged', hook({'session_id': 'b1', 'cwd': work,
                                                 'tool_name': 'Grep',
                                                 'tool_input': {'file_path': f}}), (0, ''))
        with open(os.path.join(sd, 'b1.json'), 'w', encoding='ascii') as fh:
            fh.write('{"files": 5}')
        want('corrupt state: a new stretch', read('b1', {'file_path': f}, whole), '')
        want('the saved state holds only the file entries and their four fields',
             [(set(s_), [set(e) for e in s_['files'].values()]) for s_ in
              [json.load(open(os.path.join(sd, 'b1.json'), encoding='ascii'))]],
             [({'files'}, [{'m', 't', 'n', 'r'}])])
        # an entry that would deny if trusted: valid but for one count
        key, sig = g.file_key({'cwd': work}, f), list(g.signature(os.stat(f)))
        for n, exp in ((1, True), (-1, False)):
            st_ = {'files': {key: {'m': sig, 't': 300, 'n': n, 'r': [[1, 300]]}}}
            with open(os.path.join(sd, 'v1.json'), 'w', encoding='ascii') as fh:
                json.dump(st_, fh)
            want(f'a state entry with n={n} is {"trusted" if exp else "discarded"}',
                 bool(read('v1', {'file_path': f})), exp)
        with open(os.path.join(sd, 'v2.json'), 'w', encoding='ascii') as fh:
            json.dump({'files': {key: {'m': sig, 't': 300, 'n': 1, 'esc': 0, 'r': [[1, 300]]}},
                       'pend': [], 'calls': ['0' * 16]}, fh)
        want('a state with fields of an older version is read', bool(read('v2', {'file_path': f})),
             True)
        want('and saved without them', json.load(open(os.path.join(sd, 'v2.json'), encoding='ascii')),
             {'files': {key: {'m': sig, 't': 300, 'n': 1, 'r': [[1, 300]]}}})
        # input over MAX_INPUT: no decision even when it is valid JSON (trailing blanks)
        read('mx', {'file_path': f}, whole)
        rep = {'session_id': 'mx', 'cwd': work, 'hook_event_name': 'PreToolUse',
               'tool_name': 'Read', 'tool_input': {'file_path': f}}
        raw = json.dumps(rep).encode()
        want('a valid covered repeat padded over MAX_INPUT: no output',
             hook(None, raw=raw + b' ' * g.MAX_INPUT), (0, ''))
        want('the same repeat unpadded is denied', bool(hook(None, raw=raw)[1]), True)
        if os.name == 'nt':  # paths compare case-insensitively where the file system does
            read('nocomp', {'file_path': f}, whole)
            want('the same path in other case is the same file',
                 bool(read('nocomp', {'file_path': f.upper()})), True)
        # prune: old and stale state names go, other names stay
        old = time.time() - g.MAX_AGE_S - 60
        for n in ('old.json', 'old.json.lock', 'x.json.12.tmp', 'keep.txt'):
            with open(os.path.join(sd, n), 'w') as fh:
                fh.write('{}')
            os.utime(os.path.join(sd, n), (old, old))
        with open(os.path.join(sd, 'y.json.lock.5.stale'), 'w') as fh:
            fh.write('')
        read('p1', {'file_path': f})
        want('prune: old state, lock, tmp and stale files removed, others kept',
             sorted(n for n in os.listdir(sd) if n.startswith(('old', 'x.', 'y.', 'keep'))),
             ['keep.txt'])
        want('no lock, tmp or stale file left',
             [n for n in os.listdir(sd) if n.endswith(('.lock', '.tmp', '.stale'))], [])
    # a lock held by another hook call: no decision, the state is left as it was
    with tempfile.TemporaryDirectory() as t:
        old_dir, old_wait = tempfile.tempdir, g.LOCK_WAIT_S
        tempfile.tempdir, g.LOCK_WAIT_S = t, 0.2
        try:
            f = os.path.join(t, 'a.md')
            with open(f, 'w') as fh:
                fh.write('a\n' * 10)
            d = os.path.join(t, 'lis-read-guard')
            os.makedirs(d)
            key, sig = g.file_key({'cwd': t}, f), list(g.signature(os.stat(f)))
            path = os.path.join(d, 'lk.json')
            g.save(path, {'files': {key: {'m': sig, 't': 10, 'n': 1, 'r': [[1, 10]]}}})
            before = open(path, encoding='ascii').read()
            raw = json.dumps({'session_id': 'lk', 'cwd': t, 'hook_event_name': 'PreToolUse',
                              'tool_name': 'Read', 'tool_input': {'file_path': f}}).encode()
            want('a covered repeat with the lock free is denied', bool(g.run(raw)), True)
            open(path + '.lock', 'w').close()
            t0 = time.monotonic()
            got = g.run(raw)
            waited = time.monotonic() - t0
            want('a covered repeat while the lock is held: no decision, state unchanged, '
                 'gives up after LOCK_WAIT_S',
                 (got, open(path, encoding='ascii').read() == before, 0.2 <= waited < 1.5,
                  os.path.exists(path + '.lock')), (None, True, True, True))
            old = time.time() - g.LOCK_STALE_S - 5
            os.utime(path + '.lock', (old, old))
            want('a stale lock is broken: the repeat is denied', bool(g.run(raw)), True)
        finally:
            tempfile.tempdir, g.LOCK_WAIT_S = old_dir, old_wait
    # a state dir that is a link (junction on Windows): no decision, nothing written through it
    with tempfile.TemporaryDirectory() as t:
        env = dict(os.environ, TEMP=t, TMP=t, TMPDIR=t)
        target = os.path.join(t, 'elsewhere')
        os.makedirs(target)
        try:
            if os.name == 'nt':
                import _winapi
                _winapi.CreateJunction(target, os.path.join(t, 'lis-read-guard'))
            else:
                os.symlink(target, os.path.join(t, 'lis-read-guard'))
        except OSError as e:
            fail(f'e2e link setup: {e!r}')
            return
        f = os.path.join(t, 'a.md')
        with open(f, 'w') as fh:
            fh.write('a\n' * 10)
        outs = []
        for ev in ('PreToolUse', 'PostToolUse', 'PreToolUse'):
            p = {'session_id': 'j1', 'cwd': t, 'hook_event_name': ev, 'tool_name': 'Read',
                 'tool_input': {'file_path': f}, 'tool_response': text(1, 10, 10)}
            r = subprocess.run([sys.executable, '-I', HOOK], input=json.dumps(p).encode(),
                               capture_output=True, env=env, timeout=20)
            outs.append(r.stdout.decode('ascii', 'replace').strip())
        CHECKS[0] += 1
        if outs != ['', '', ''] or os.listdir(target):
            fail(f'e2e linked state dir: {outs} {os.listdir(target)}')


def both(fail):
    """read-guard with the real loop-guard, registered as claude-local.ps1 does: both
    PreToolUse hooks see every Read, the call runs only when neither denies, and both
    PostToolUse hooks see a call that ran. The invariant: no denial text promises anything a
    later call can contradict. read-guard's reasons promise no retry; what they say a later
    call gets (a Read of more than SLICE_MAX lines that includes lines not read yet passes)
    is checked here by making that call."""
    lg = os.path.join(HERE, '..', 'loop-guard.py')
    with tempfile.TemporaryDirectory() as t:
        env = dict(os.environ, TEMP=t, TMP=t, TMPDIR=t)
        files, texts = {}, []
        for n, lines in (('a.md', 300), ('b.md', 40), ('c.md', 40)):
            files[n] = os.path.join(t, n)
            with open(files[n], 'w') as fh:
                fh.write('line\n' * lines)

        def hook(h, p):
            r = subprocess.run([sys.executable, '-I', h], input=json.dumps(p).encode(),
                               capture_output=True, env=env, timeout=20)
            o = r.stdout.decode('ascii', 'replace').strip()
            h_ = json.loads(o)['hookSpecificOutput'] if o else {}
            if h_.get('permissionDecision') == 'deny':
                texts.append((h, h_['permissionDecisionReason']))
                return 'deny'
            return 'pass'

        def pre(sid, n, off=None, lim=None):
            tin = {'file_path': files[n]}
            if off is not None:
                tin.update(offset=off, limit=lim or 1)
            p = {'session_id': sid, 'cwd': t, 'hook_event_name': 'PreToolUse',
                 'tool_name': 'Read', 'tool_input': tin}
            return p, hook(HOOK, p), hook(lg, p)

        def post(p):
            tin = p['tool_input']
            total = 300 if tin['file_path'] == files['a.md'] else 40
            start = tin.get('offset', 1)
            num = min(total, start + tin.get('limit', 2000) - 1) - start + 1
            q = dict(p, hook_event_name='PostToolUse', tool_response=text(start, num, total))
            hook(HOOK, q)
            hook(lg, q)

        def call(sid, n, off=None, lim=None):
            """One Read on its own: 'ran', 'RG' (read-guard denied), 'LG' or 'RG+LG'."""
            p, a, b = pre(sid, n, off, lim)
            ran = a == b == 'pass'
            if ran:
                post(p)
            return 'ran' if ran else '+'.join(x for x, d in (('RG', a), ('LG', b)) if d == 'deny')

        def last():
            return next((r for h, r in reversed(texts) if h == HOOK), '')

        def want(name, got, exp):
            CHECKS[0] += 1
            if got != exp:
                fail(f'both hooks {name}: want {exp!r} got {got!r}')

        # identical Reads: read-guard denies each repeat; loop-guard joins at the 4th
        want('identical Reads: read, then denied every time',
             [call('w1', 'a.md') for _ in range(5)], ['ran', 'RG', 'RG', 'RG+LG', 'RG+LG'])
        want('whole file read: the reason points to Grep only',
             ('use Grep' in last(), 'Read more than' in last(), 'every line' in last()),
             (True, False, True))
        # after 10 other calls loop-guard lets it through, read-guard still denies it
        got = [call('w1', 'b.md', off=i + 1) for i in range(10)] + [call('w1', 'a.md')]
        want('ten other Reads, then the identical Read: read-guard alone denies it', got,
             ['ran'] * 10 + ['RG'])
        # part of the file read: the advice in the reason is followed and the Read runs
        got = [call('w2', 'a.md', 1, 100), call('w2', 'a.md', 10, 20)]
        m = re.search(r'Read more than (\d+) lines.*the first are (\d+)-', last())
        got.append(call('w2', 'a.md', int(m.group(2)), int(m.group(1)) + 1) if m else None)
        want('part read: denied, then the Read the reason suggests runs', got, ['ran', 'RG', 'ran'])
        # many slices: the Rule B advice is followed and the Read runs
        got = [call('w6', 'a.md', 1 + 20 * i, 20) for i in range(14)]
        got.append(call('w6', 'a.md', 281, 51))
        want('slices: the 14th denied, then a Read of 51 lines with it runs', got,
             ['ran'] * 13 + ['RG', 'ran'])
        # a compaction resets read-guard but not loop-guard's window
        call('w5', 'a.md')
        for ev in ({'hook_event_name': 'PreCompact', 'trigger': 'auto'},
                   {'hook_event_name': 'SessionStart', 'source': 'compact'}):
            hook(HOOK, dict(ev, session_id='w5', cwd=t))
        want('compaction: the Read after it runs, the next is denied',
             [call('w5', 'a.md'), call('w5', 'a.md')], ['ran', 'RG'])
        # one Read made twice in one parallel batch: both pass and run; the next is denied
        p1, p2 = pre('w4', 'a.md'), pre('w4', 'a.md')
        post(p1[0])
        post(p2[0])
        want('batch duplicate: both ran, the next identical Read is denied',
             (p1[1:], p2[1:], call('w4', 'a.md')), (('pass', 'pass'), ('pass', 'pass'), 'RG'))
        # a parallel batch of 3 Reads where call 1 is denied
        call('w3', 'a.md')
        batch = [pre('w3', n) for n in ('a.md', 'b.md', 'c.md')]
        for p, a, b in batch:
            if a == b == 'pass':
                post(p)
        want('batch: call 1 denied by read-guard, calls 2 and 3 pass',
             [(a, b) for _, a, b in batch], [('deny', 'pass'), ('pass', 'pass'), ('pass', 'pass')])
        # the invariant over every denial text both hooks gave
        rg = [r for h, r in texts if h == HOOK]
        want('read-guard denied, and so did loop-guard', (len(rg) > 5, len(texts) > len(rg)),
             (True, True))
        want('no read-guard reason promises a later call',
             sorted({m for r in rg for m in PROMISE_RE.findall(r)}), [])
        want('no loop-guard reason promises a later call',
             sorted({m for h, r in texts if h != HOOK
                     for m in re.findall(r'will be allowed|will pass|repeat this exact|try again',
                                         r, re.I)}), [])


def main():
    fails = []
    core(fails.append)
    e2e(fails.append)
    both(fails.append)
    pins = (('SLICE_READS', 11), ('SLICE_READS', 13), ('SLICE_MAX', 49), ('SLICE_MAX', 51),
            ('DEFAULT_LIMIT', 1999), ('DEFAULT_LIMIT', 2001))
    n = CHECKS[0] + len(pins)
    # mutation pins: the core cases must go red when a constant moves by one
    for const, val in pins:
        old = getattr(g, const)
        setattr(g, const, val)
        red = []
        try:
            core(red.append)
        except Exception as e:
            red.append(repr(e))
        setattr(g, const, old)
        if not red:
            fails.append(f'mutation pin: {const} {old}->{val} stayed green')
    for f in fails:
        print('FAIL', f)
    print(f'{n - len(fails)}/{n} passed')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
