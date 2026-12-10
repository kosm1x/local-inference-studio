"""Unit tests for scripts/hooks/loop-guard.py. Run: python -I scripts/hooks/tests/loop-guard_test.py [hook]

Exit 0 = all pass. The optional argument is a hook file to test instead of the default
(used to prove that file mutants go red; the WINDOW, THRESHOLD, EDIT_STREAK_MAX,
STOP_AFTER, WEB_BUDGET, BUDGET_STOP_AFTER, OUT_WARN_AT, OUT_STOP_AT, OUT_WINDOW, OUT_MIN_LEN, acquire and
mut_path mutants are pinned in-suite below). End-to-end cases run
the hook as Claude Code does (stdin JSON, python -I) with TEMP/TMP/TMPDIR pointed at a
throwaway directory, so no real session state is touched.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, '..', 'loop-guard.py')
spec = importlib.util.spec_from_file_location('loop_guard', HOOK)
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

A = ('Glob', {'pattern': 'scripts/**/*'})
B = ('Glob', {'pattern': 'bench/*'})
C = ('Glob', {'pattern': 'docs/**'})
D = ('Glob', {'pattern': 'config/*'})
R = ('Read', {'file_path': 'src/text.js'})
T = ('Bash', {'command': 'node --test'})


def other(i):
    return ('Read', {'file_path': f'f{i}.txt'})


CHECKS = [0]


def seq(calls):
    """Feed calls through the pure rule; return the decision kinds ('deny' or None)."""
    s, out = g.fresh(), []
    for name, ti in calls:
        d, s = g.step(s, name, ti)
        out.append(d[0] if d else None)
    return out


def core(fail):
    """Rule cases. fail(name) records a failure. Used on the real module and on mutants."""
    def want(name, got, exp):
        CHECKS[0] += 1
        if got != exp:
            fail(f'{name}: want {exp} got {got}')

    want('first and second repeat pass, third repeat denied', seq([A] * 4), [None, None, None, 'deny'])
    want('loop keeps being denied', seq([A] * 6), [None, None, None, 'deny', 'deny', 'deny'])
    want('cycle of 4: 12 calls pass, the third repeat of each is denied',
         seq([A, B, C, D] * 4), [None] * 12 + ['deny'] * 4)
    want('reordered keys are one call (canonical JSON)',
         seq([('Grep', {'pattern': '.', 'path': 'x'}), ('Grep', {'path': 'x', 'pattern': '.'})] * 2),
         [None, None, None, 'deny'])
    # window: 3 x A then 9 others keeps all three A in the last 12 -> deny; 10 others -> one A slid out
    want('window 12 still holds 3 earlier calls', seq([A] * 3 + [other(i) for i in range(9)] + [A])[-1], 'deny')
    want('window slides after 12 calls', seq([A] * 3 + [other(i) for i in range(10)] + [A])[-1], None)
    want('window slides (12 others)', seq([A] * 3 + [other(i) for i in range(12)] + [A])[-1], None)
    # mutation tools
    edit = ('Edit', {'file_path': 'src/text.js', 'old_string': 'a', 'new_string': 'b'})
    want('identical Edit: third in a row denied', seq([edit] * 6), [None, None] + ['deny'] * 4)
    want('identical Write: third in a row denied', seq([('Write', {'file_path': 'x', 'content': 'y'})] * 5),
         [None, None] + ['deny'] * 3)
    wa = ('Write', {'file_path': 'src/a.ts', 'content': 'X'})
    wa2 = ('Write', {'file_path': 'src/a.ts', 'content': 'Y'})
    wb = ('Write', {'file_path': 'src/b.ts', 'content': 'X'})
    cat = ('Bash', {'command': 'cat src/a.ts'})
    want('identical Write x3: third denied', seq([wa] * 3), [None, None, 'deny'])
    want('identical Write x2: both pass', seq([wa] * 2), [None, None])
    want('a differing Write passes', seq([wa, wa, wa2]), [None, None, None])
    want('a differing Write resets the run', seq([wa, wa, wa2, wa2, wa]), [None] * 5)
    want('a non-mutation does not reset the run', seq([wa, wa, cat, wa]), [None, None, None, 'deny'])
    want('a denied Write stays denied until a different one',
         seq([wa, wa, wa, wa, wa2]), [None, None, 'deny', 'deny', None])
    same = ('Edit', {'file_path': 'src/a.ts', 'old_string': 'a', 'new_string': 'a'})
    want('identical no-op Edit x3: third denied', seq([same] * 3), [None, None, 'deny'])
    want('same content to another path is not identical', seq([wa, wa, wb]), [None, None, None])
    s = g.fresh()
    for name, ti in [wa, wa, wa2]:
        _, s = g.step(s, name, ti)
    want('a differing Write sets mut_repeat to 0', s.get('mut_repeat'), 0)
    s, ds = g.fresh(), []
    for name, ti in [wa] * 4:
        d, s = g.step(s, name, ti)
        ds.append(d)
    rm = ds[2][1] if ds[2] else ''
    CHECKS[0] += 1
    if not ('loop guard' in rm and 'Write of src/a.ts' in rm
            and 'identical to the previous 2 Write/Edit calls' in rm
            and 'If another tool changed the file since' in rm
            and 'stop and continue with the next step' in rm
            and 'read the file back' not in rm
            and all(ord(ch) < 128 for ch in rm)):
        fail(f'identical mutation reason wording: {rm!r}')
    want('a denied mutation keeps counting', s.get('mut_repeat'), 3)
    edits = [('Edit', {'file_path': 'src/text.js', 'old_string': str(i), 'new_string': 'z'}) for i in range(4)]
    want('re-run after each new edit is not a loop',
         seq([T, edits[0], T, edits[1], T, edits[2], T, edits[3], T]), [None] * 9)
    want('re-read after a new edit is not a loop', seq([R, R, R, edits[0], R]), [None] * 5)
    want('an identical repeated Edit does not reset the window', seq([R, edit, R, edit, R, edit, R, edit, R])[-1],
         'deny')
    # same-file edit streak (2026-12-06: 13 different Edits in a row to one notes file)
    notes = [('Edit', {'file_path': 'C:\\w\\NOTES.md', 'old_string': f'a{i}', 'new_string': f'b{i}'})
             for i in range(24)]
    want('10 different Edits of one file in a row pass', seq(notes[:10]), [None] * 10)
    want('the 11th different Edit of one file in a row is denied', seq(notes[:11]), [None] * 10 + ['deny'])
    want('a streak stays denied while it lasts', seq(notes[:13]), [None] * 10 + ['deny'] * 3)
    want('a Read between resets the streak', seq(notes[:10] + [R] + notes[10:20]), [None] * 21)
    want('a denial is not permanent: after a Read the file can be edited again',
         seq(notes[:11] + [T] + notes[11:12]), [None] * 10 + ['deny', None, None])
    want('a second streak gets the same limit', seq(notes[:10] + [T] + notes[10:21])[-2:], [None, 'deny'])
    other_file = [('Edit', {'file_path': 'C:\\w\\src.js', 'old_string': f'a{i}', 'new_string': f'b{i}'})
                  for i in range(12)]
    want('Edits alternating between two files pass',
         seq([x for pair in zip(notes[:12], other_file) for x in pair]), [None] * 24)
    want('an Edit of another file resets the streak', seq(notes[:10] + other_file[:1] + notes[10:20]),
         [None] * 21)
    want('a poll resets the streak', seq(notes[:10] + [('Bash', {'command': 'sleep 5'})] + notes[10:12]),
         [None] * 13)
    mixed_kinds = ([('Write', {'file_path': 'c:/w/notes.md', 'content': 'x'}),
                    ('MultiEdit', {'file_path': 'C:/W/Notes.md', 'edits': []})] + notes[:9])
    want('Write, MultiEdit and Edit of one file count together (slashes and case ignored)',
         seq(mixed_kinds), [None] * 10 + ['deny'])
    forms = ['notes.md', './notes.md', '.\\NOTES.md', 'sub/../notes.md', 'a//../notes.md']
    rel = [('Edit', {'file_path': forms[i % 5], 'old_string': f'a{i}', 'new_string': f'b{i}'})
           for i in range(11)]
    want('relative forms of one path count together (normpath)', seq(rel), [None] * 10 + ['deny'])
    want('a relative and an absolute form count apart (never resolved on disk)',
         seq(rel[:10] + [('Edit', {'file_path': 'C:/w/notes.md', 'old_string': 'q', 'new_string': 'r'})])[-1],
         None)
    raw ='{"file_path":"C:\\\\w\\\\notes.md","old_string":"x' + 'y' * 500
    unp_path = ('Edit', {'__unparsedToolInput': {'raw': raw, 'len': 60000}})
    unp_none = ('Edit', {'__unparsedToolInput': {'raw': '{"old_string":"' + 'y' * 500, 'len': 60000}})
    want('an unparsed input counts for the file_path in its raw text',
         seq(notes[:10] + [unp_path]), [None] * 10 + ['deny'])
    want('an unparsed input without a file_path neither counts nor resets',
         seq(notes[:9] + [unp_none] + notes[9:11]), [None] * 11 + ['deny'])
    for bad in ({'__unparsedToolInput': 'x'}, {'__unparsedToolInput': {'raw': 5}}, {'file_path': 7}, {}):
        try:
            got = seq(notes[:10] + [('Edit', bad)])[-1]
        except Exception as e:
            got = repr(e)
        want(f'a mutation input {bad!r} without a usable path gives no streak deny', got, None)
    s, ds = g.fresh(), []
    for name, ti in notes[:11]:
        d, s = g.step(s, name, ti)
        ds.append(d)
    rs = ds[10][1] if ds[10] else ''
    CHECKS[0] += 1
    if rs != ('loop guard: 10 changes in a row to C:\\w\\NOTES.md with no other tool call between '
              'them; this Edit is one more. Read the file or run the tests before changing it '
              'again, then continue the task.'):
        fail(f'edit streak reason wording: {rs!r}')
    want('the streak state', (s.get('edit_path'), s.get('edit_run')), ('c:/w/notes.md', 11))
    # polls
    wait = ('Bash', {'command': 'timeout 590 bash -c "until grep -q done out.txt; do sleep 10; done"'})
    want('a wait command is never denied', seq([wait] * 6), [None] * 6)
    want('Start-Sleep poll is never denied', seq([('PowerShell', {'command': 'Start-Sleep 5; Get-Job'})] * 5),
         [None] * 5)
    want('curl --connect-timeout is not a wait word', seq([('Bash', {'command': 'curl --connect-timeout 2 x'})] * 4)[-1],
         'deny')
    want('a wait word as an argument is not a poll',
         seq([('Bash', {'command': 'grep -rn timeout src/'})] * 4), [None, None, None, 'deny'])
    want('wait word after && is a poll',
         seq([('Bash', {'command': 'cd out && sleep 5'})] * 4), [None] * 4)
    want('wait word on a new line is a poll',
         seq([('Bash', {'command': 'cd out\nsleep 5'})] * 4), [None] * 4)
    want('Wait-Job after a pipe is a poll',
         seq([('PowerShell', {'command': 'Get-Job | Wait-Job -Timeout 5'})] * 4), [None] * 4)
    want('wait word inside a quoted powershell payload is a poll',
         seq([('Bash', {'command': "powershell -NoProfile -Command 'Start-Sleep 5; Get-Job'"})] * 4),
         [None] * 4)
    want('wait word in a { } group is a poll',
         seq([('Bash', {'command': '{ sleep 1; }'})] * 4), [None] * 4)
    for poll in ('BashOutput', 'TaskOutput'):
        want(f'{poll} is a poll, never denied',
             seq([(poll, {'bash_id': 'b1'})] * 5), [None] * 5)
    want('non-wait Bash loop is denied', seq([T] * 4)[-1], 'deny')
    # reasons
    s, ds = g.fresh(), []
    for name, ti in [A] * 6:
        d, s = g.step(s, name, ti)
        ds.append(d)
    r1 = ds[3][1] if ds[3] else ''
    CHECKS[0] += 3
    if not ('loop guard' in r1 and 'Glob' in r1 and 'was made 3 times among the last 12 counted calls' in r1
            and 'do not repeat it' in r1 and 'report what blocks you' in r1
            and 'has not changed' not in r1):
        fail(f'first deny reason wording: {r1!r}')
    r3 = ds[5][1] if ds[5] else ''
    if not ('denied 2 times' in r3 and 'Stop calling it' in r3
            and 'or report what blocks you' in r3):
        fail(f'escalated reason after 2 denials: {r3!r}')
    if not all(ord(ch) < 128 for d in ds if d for ch in d[1]):
        fail('reason must be ASCII')


def stops(calls, s=None):
    """Feed calls through guard(); return the indexes whose decision ends the turn."""
    s, out = s or g.fresh(), []
    for i, (name, ti) in enumerate(calls):
        d, s = g.guard(s, name, ti)
        if d and d[2]:
            out.append(i)
    return out


def stop_cases(fail):
    """Stop rule (2026-12-07: 115 denials in a row, the model never stopped) and the shell
    hash without description. Used on the real module and on the STOP_AFTER mutants."""
    def want(name, got, exp):
        CHECKS[0] += 1
        if got != exp:
            fail(f'{name}: want {exp} got {got}')

    # A x3 passes, then every A is denied: denials 1-4 are plain, the 5th also stops
    want('stop at the 5th denial in a row', stops([A] * 8), [7])
    want('4 denials in a row do not stop', stops([A] * 7), [])
    want('a passed call resets the run', stops([A] * 7 + [other(0)] + [A] * 5), [12])
    want('a passed call resets the run (4 denials after it do not stop)',
         stops([A] * 7 + [other(0)] + [A] * 4), [])
    want('the run starts again after a stop', stops([A] * 13), [7, 12])
    wa = ('Write', {'file_path': 'src/a.ts', 'content': 'X'})
    want('denials by different rules count together',
         stops([wa, wa, A, A, A, wa, A, wa, A, wa]), [9])
    s, ds = g.fresh(), []
    for name, ti in [A] * 8:
        d, s = g.guard(s, name, ti)
        ds.append(d)
    want('plain denials carry no stopReason', [d[2] for d in ds[3:7]], [None] * 4)
    want('a stop is still a deny with the rule reason',
         (ds[7][0], ds[7][1].startswith('loop guard: this exact Glob call')) if ds[7] else None,
         ('deny', True))
    want('stopReason wording', ds[7][2] if ds[7] else None,
         'loop guard: ended the turn. The model made 5 tool calls in a row that the loop '
         'guard denied (the last one Glob) and kept repeating them. Send a new message to '
         'continue.')
    want('deny_run after a stop', s['deny_run'], 0)
    want('guard changes only deny_run beyond step()',
         dict(g.guard(g.fresh(), *A)[1], deny_run=None), dict(g.step(g.fresh(), *A)[1], deny_run=None))
    CHECKS[0] += 1
    tool = 'Gr\xe9p'  # a non-ASCII name; an escape keeps the source ASCII
    uni = g.guard(dict(g.fresh(), deny_run=g.STOP_AFTER, calls=[g.call_hash(tool, {})] * 3),
                  tool, {})[0]
    if not (uni and uni[2] and uni[2].isascii() and 'Gr\\xe9p' in uni[2]):
        fail(f'stopReason with a non-ASCII tool name must be ASCII: {uni!r}')
    # description is not part of a shell call
    for tool in ('Bash', 'PowerShell'):
        calls = [(tool, {'command': 'wc -l x.ts', 'description': f'count lines, try {i}'})
                 for i in range(4)]
        want(f'{tool}: a reworded description is the same call', seq(calls),
             [None, None, None, 'deny'])
        want(f'{tool}: a timeout still makes another call',
             seq([(tool, {'command': 'wc -l x.ts', 'timeout': 1000 * (i + 1)}) for i in range(4)]),
             [None] * 4)
        want(f'{tool}: run_in_background still makes another call',
             seq([(tool, {'command': 'wc -l x.ts', 'run_in_background': i % 2 == 0,
                          'description': 'd'}) for i in range(4)]), [None] * 4)
    for tool in ('Agent', 'Task', 'mcp__x__run'):
        want(f'{tool}: description still makes another call',
             seq([(tool, {'prompt': 'p', 'description': f'd{i}'}) for i in range(4)]), [None] * 4)
    want('a Bash input is not changed by the hash',
         g.call_hash('Bash', {'command': 'x', 'description': 'd'}) == g.call_hash('Bash', {'command': 'x'}),
         True)


def stop_state_case(fail):
    """deny_run state: a file without it (old version) loads with the window; a bad value
    restarts only the stop count; a saved run carries across hook runs."""
    def want(name, got, exp):
        CHECKS[0] += 1
        if got != exp:
            fail(f'{name}: want {exp} got {got}')

    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, 'old.json')
        h = g.call_hash(*A)
        old = {'calls': [h] * 3, 'denied': {h: 1}, 'last_mut': None, 'mut_repeat': 0,
               'drift_prev': {}, 'drift_run': {}, 'drift_denied': {}, 'web_run': 0,
               'edit_path': None, 'edit_run': 0}
        with open(p, 'w', encoding='ascii') as f:
            json.dump(old, f)
        s = g.load(p)
        want('a state file without deny_run loads with its window', (s['calls'], s['deny_run']),
             ([h] * 3, 0))
        want('and the loop is still denied', g.guard(s, *A)[0][0], 'deny')
        for bad in ('x', None, True, -5, 1.5):
            with open(p, 'w', encoding='ascii') as f:
                json.dump(dict(old, deny_run=bad), f)
            try:
                s = g.load(p)
                got = (s['calls'], s['deny_run'])
            except Exception as e:
                got = repr(e)
            want(f'deny_run {bad!r} restarts the stop count and keeps the window', got, ([h] * 3, 0))
        with open(p, 'w', encoding='ascii') as f:
            json.dump(dict(old, deny_run=g.STOP_AFTER), f)
        d = g.guard(g.load(p), *A)[0]
        want('a saved run of STOP_AFTER: the next denial stops', bool(d and d[2]), True)


def stop_e2e(fail):
    """The hook output as Claude Code reads it: a stop adds continue false and stopReason
    next to the deny; a plain deny has neither."""
    with tempfile.TemporaryDirectory() as t:
        env = dict(os.environ, TEMP=t, TMP=t, TMPDIR=t)
        p = {'session_id': 'stop1', 'tool_name': A[0], 'tool_input': A[1], 'cwd': t,
             'hook_event_name': 'PreToolUse'}
        outs = []
        for _ in range(9):
            r = subprocess.run([sys.executable, '-I', HOOK], input=json.dumps(p).encode(),
                               capture_output=True, env=env, timeout=20)
            outs.append((r.returncode, r.stdout.decode('ascii', 'replace').strip()))
        CHECKS[0] += 4
        if [rc for rc, _ in outs] != [0] * 9 or [o for _, o in outs[:3]] != [''] * 3:
            fail(f'e2e stop: the first 3 calls give no output, all exit 0: {outs[:3]}')
        plain = json.loads(outs[3][1]) if outs[3][1] else {}
        if set(plain) != {'hookSpecificOutput'}:
            fail(f'e2e stop: a plain deny has only hookSpecificOutput: {plain}')
        stop = json.loads(outs[7][1]) if outs[7][1] else {}
        hso = stop.get('hookSpecificOutput', {})
        if not (stop.get('continue') is False and isinstance(stop.get('stopReason'), str)
                and stop['stopReason'].isascii() and 'Glob' in stop['stopReason']
                and '5 tool calls in a row' in stop['stopReason']
                and hso.get('hookEventName') == 'PreToolUse'
                and hso.get('permissionDecision') == 'deny'
                and hso.get('permissionDecisionReason')):
            fail(f'e2e stop output: {outs[7][1]!r}')
        after_stop = json.loads(outs[8][1]) if outs[8][1] else {}
        if 'continue' in after_stop or after_stop.get('hookSpecificOutput', {}).get(
                'permissionDecision') != 'deny':
            fail(f'e2e after a stop: a plain deny again: {outs[8][1]!r}')


def prompt_e2e(fail):
    """UserPromptSubmit (a new user message) clears the repeat window and the stop count,
    keeps the other state, prints nothing and exits 0; an event the guard does not handle
    gives no decision and no state change."""
    with tempfile.TemporaryDirectory() as t:
        env = dict(os.environ, TEMP=t, TMP=t, TMPDIR=t)
        sd = os.path.join(t, 'lis-loop-guard')

        def hook(sid, ev, tool=A, with_tool=False):
            p = {'session_id': sid, 'cwd': t}
            if ev is not None:  # None: no hook_event_name key at all
                p['hook_event_name'] = ev
            if ev == 'UserPromptSubmit':
                p['prompt'] = 'I changed the file, read it again'
            if ev != 'UserPromptSubmit' or with_tool:
                p.update(tool_name=tool[0], tool_input=tool[1])
            r = subprocess.run([sys.executable, '-I', HOOK], input=json.dumps(p).encode(),
                               capture_output=True, env=env, timeout=20)
            return r.returncode, r.stdout.decode('ascii', 'replace').strip(), r.stderr

        def state(sid):
            try:
                with open(os.path.join(sd, sid + '.json'), encoding='ascii') as f:
                    return json.load(f)
            except OSError:
                return None

        CHECKS[0] += 6
        outs = [hook('u1', 'PreToolUse') for _ in range(7)]
        dec = ['deny' if o else None for _, o, _ in outs]
        s = state('u1') or g.fresh()
        if dec != [None] * 3 + ['deny'] * 4 or s['deny_run'] != 4:
            fail(f'e2e prompt: A x7 -> 3 pass, 4 denied, deny_run 4: {dec} {s}')
        s.update(last_mut='m', mut_repeat=1, edit_path='a.txt', edit_run=3, web_run=5,
                 web_total=g.WEB_BUDGET, budget_denied=3, drift_prev={'search': ['x']},
                 drift_run={'search': 1}, outs=[['0123456789abcdef:600', 'fedcba9876543210']])
        with open(os.path.join(sd, 'u1.json'), 'w', encoding='ascii') as f:
            json.dump(s, f)
        got = hook('u1', 'UserPromptSubmit')
        after = state('u1')
        if got != (0, '', b'') or after != dict(s, calls=[], denied={}, deny_run=0, outs=[],
                                                web_total=0, budget_denied=0):
            fail(f'e2e prompt: no output, exit 0, only calls/denied/deny_run/outs/web_total/'
                 f'budget_denied cleared: {got} {after}')
        got = [hook('u1', 'PreToolUse')[1] for _ in range(3)]
        if got != [''] * 3:
            fail(f'e2e prompt: after the new message the re-read passes (no 5th denial, no '
                 f'stop): {got}')
        before = state('u1')
        got = [hook('u1', ev) for ev in ('PostToolUseFailure', 'Stop', 'SessionStart', 7)]
        if got != [(0, '', b'')] * 4 or state('u1') != before:
            fail(f'e2e prompt: an unknown event gives no output and no state change: {got}')
        got = [hook('u2', ev) for ev in ('PostToolUseFailure', 'UserPromptSubmit')]
        got.append(hook('../x', 'UserPromptSubmit'))
        if got != [(0, '', b'')] * 3 or sorted(os.listdir(sd)) != ['u1.json', 'u2.json']:
            fail(f'e2e prompt: unknown event writes nothing; bad session id no file: '
                 f'{got} {sorted(os.listdir(sd))}')
        if state('u2') != g.fresh():
            fail(f'e2e prompt: a first message makes a fresh state: {state("u2")}')
        CHECKS[0] += 2
        got = [hook('u3', None)[1] for _ in range(4)]
        dec = ['deny' if o else None for o in got]
        if dec != [None] * 3 + ['deny'] or '"permissionDecision": "deny"' not in got[3]:
            fail(f'e2e prompt: no hook_event_name reads as PreToolUse (4th repeat denied): '
                 f'{got}')
        got = hook('u3', 'UserPromptSubmit', with_tool=True)
        after = state('u3')
        if got != (0, '', b'') or not after or (after['calls'], after['denied'],
                                                after['deny_run']) != ([], {}, 0):
            fail(f'e2e prompt: a UserPromptSubmit that also carries tool_name/tool_input '
                 f'prints nothing and clears the window: {got} {after}')


def lock_cases(fail):
    """acquire takes the lock file and a second acquire waits, then gives up. Used on the
    real module and on the acquire mutant."""
    CHECKS[0] += 2
    with tempfile.TemporaryDirectory() as t:
        lock = os.path.join(t, 'x.json.lock')
        old_wait = g.LOCK_WAIT_S
        g.LOCK_WAIT_S = 0.1
        try:
            if not (g.acquire(lock) and os.path.exists(lock)):
                fail('acquire must create the lock file')
            if g.acquire(lock):
                fail('a second acquire while the lock is held must return False')
        finally:
            g.LOCK_WAIT_S = old_wait


def permission_case(fail):
    """Windows: creating a lock that is still "delete pending" raises PermissionError;
    acquire must treat it as busy and retry, not raise."""
    CHECKS[0] += 1
    with tempfile.TemporaryDirectory() as t:
        lock = os.path.join(t, 'x.json.lock')
        real, n = g.os.open, [0]

        def flaky(*a, **k):
            n[0] += 1
            if n[0] == 1:
                raise PermissionError(13, 'delete pending', lock)
            return real(*a, **k)
        g.os.open = flaky
        try:
            if g.acquire(lock) is not True:
                fail('acquire after a PermissionError must retry and take the lock')
        except Exception as e:
            fail(f'acquire after a PermissionError raised {e!r}')
        finally:
            g.os.open = real
            if os.path.exists(lock):
                os.remove(lock)


def run_hook(env, payload, raw=None):
    inp = raw if raw is not None else json.dumps(payload)
    r = subprocess.run([sys.executable, '-I', HOOK], input=inp.encode('utf-8') if isinstance(inp, str) else inp,
                       capture_output=True, env=env, timeout=20)
    out = r.stdout.decode('ascii', 'replace').strip()
    dec = json.loads(out)['hookSpecificOutput']['permissionDecision'] if out else None
    return r.returncode, dec, r.stderr.decode('utf-8', 'replace')


def e2e(fail):
    with tempfile.TemporaryDirectory() as t:
        env = dict(os.environ, TEMP=t, TMP=t, TMPDIR=t)
        sd = os.path.join(t, 'lis-loop-guard')

        def call(sid, tool=A, raw=None):
            p = {'session_id': sid, 'tool_name': tool[0], 'tool_input': tool[1], 'cwd': t,
                 'hook_event_name': 'PreToolUse'}
            if sid is None:
                del p['session_id']
            return run_hook(env, p, raw)

        CHECKS[0] += 16  # e2e checks below, one per block
        got = [call('s1')[1] for _ in range(4)]
        if got != [None, None, None, 'deny']:
            fail(f'e2e third repeat denied: {got}')
        if call('s2')[1] is not None:
            fail('e2e another session_id is isolated')
        # corrupt state: no decision, no traceback, state starts fresh
        with open(os.path.join(sd, 's3.json'), 'w') as f:
            f.write('{not json')
        rc, dec, err = call('s3')
        if rc != 0 or dec is not None or 'Traceback' in err:
            fail(f'e2e corrupt state must give no decision: rc={rc} dec={dec} err={err[:120]!r}')
        with open(os.path.join(sd, 's3.json')) as f:
            if len(json.load(f)['calls']) != 1:
                fail('e2e corrupt state is replaced by a fresh one')
        with open(os.path.join(sd, 's4.json'), 'w') as f:
            json.dump({'calls': 'x', 'denied': []}, f)
        if call('s4')[1] is not None:
            fail('e2e wrong-shape state must give no decision')
        # oversized input: no decision, state untouched
        big = ('Read', {'file_path': 'x' * (g.MAX_INPUT + 10)})
        for _ in range(5):
            rc, dec, err = call('s5', big)
        if rc != 0 or dec is not None or os.path.exists(os.path.join(sd, 's5.json')):
            fail(f'e2e oversized input must give no decision and no state: rc={rc} dec={dec}')
        # missing / unsafe session_id
        for sid in (None, '', '../evil', 'a/b', 'x' * 200, 5, 'a\n'):
            for _ in range(4):
                rc, dec, err = call(sid)
            if rc != 0 or dec is not None:
                fail(f'e2e session_id {sid!r} must give no decision: rc={rc} dec={dec}')
                break  # one check: fail once
        if os.path.exists(os.path.join(t, 'evil.json')):
            fail('e2e path traversal wrote outside the state dir')
        # malformed input
        for raw in ['', '{not json', '[1, 2]', '"s"', json.dumps({'session_id': 's6', 'tool_name': 'Read'}),
                    json.dumps({'session_id': 's6', 'tool_name': 'Read', 'tool_input': 'x'}),
                    json.dumps({'session_id': 's6', 'tool_input': {}}), b'\xff\xfe\x00']:
            rc, dec, err = call('s6', raw=raw)
            if rc != 0 or dec is not None or 'Traceback' in err:
                fail(f'e2e malformed {raw!r:.40} must give exit 0 and no output: rc={rc} err={err[:120]!r}')
                break  # one check: fail once
        # prune: a 25 h old file goes, a 1 h old file stays
        old, new = os.path.join(sd, 'old.json'), os.path.join(sd, 'new.json')
        for p, age in ((old, 25 * 3600), (new, 3600)):
            with open(p, 'w') as f:
                f.write('{}')
            os.utime(p, (time.time() - age, time.time() - age))
        strays = [os.path.join(sd, x) for x in ('Other.json', 'a.b.json', 'x.txt.lock')]
        for p in strays:                        # audit C1: not state names, never pruned
            with open(p, 'w') as f:
                f.write('{}')
            os.utime(p, (time.time() - 25 * 3600,) * 2)
        call('s7')
        if os.path.exists(old) or not os.path.exists(new):
            fail(f'e2e prune: old exists={os.path.exists(old)} new exists={os.path.exists(new)}')
        CHECKS[0] += 1
        if not all(os.path.exists(p) for p in strays):
            fail('e2e prune removed a name that is not a state name')
        for p in strays:                        # the leftover check below reads .lock names
            if os.path.exists(p):
                os.remove(p)
        # parallel calls (one tool batch): 8 hook processes started together from threads
        # overlap; the lock keeps every call
        start = threading.Barrier(8)

        def par(i):
            start.wait()
            call('s8', ('Read', {'file_path': f'p{i}'}))
        threads = [threading.Thread(target=par, args=(i,)) for i in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        with open(os.path.join(sd, 's8.json')) as f:
            n = len(json.load(f)['calls'])
        if n != 8:
            fail(f'e2e parallel calls: want 8 recorded, got {n}')
        # a stale lock (20 s old, a crashed hook) is broken and the call is recorded
        lock = os.path.join(sd, 's9.json.lock')
        open(lock, 'w').close()
        os.utime(lock, (time.time() - 20, time.time() - 20))
        call('s9')
        s9 = os.path.join(sd, 's9.json')
        if not (os.path.exists(s9) and len(json.load(open(s9))['calls']) == 1):
            fail('e2e stale lock: the call was not recorded')
        # session_id case does not split a window; a non-ASCII tool name is hashed
        got = [call(sid)[1] for sid in ('S10', 'S10', 's10', 's10')]
        if got != [None, None, None, 'deny']:
            fail(f'e2e session_id case must share one window: {got}')
        uni = ('Gr\u00e9p', {'pattern': '\u00e9t\u00e9'})
        got = [call('s11', uni)[1] for _ in range(4)]
        if got != [None, None, None, 'deny']:
            fail(f'e2e non-ASCII tool name: {got}')
        w = ('Write', {'file_path': 'src/a.ts', 'content': 'X'})
        got = [call('s12', w)[1] for _ in range(3)]
        if got != [None, None, 'deny']:
            fail(f'e2e identical Write: {got}')
        CHECKS[0] += 1
        notes = [('Edit', {'file_path': 'notes.md', 'old_string': f'a{i}', 'new_string': f'b{i}'})
                 for i in range(11)]
        got = [call('s13', x)[1] for x in notes[:10]] + [call('s14', notes[10])[1],
                                                          call('s13', notes[10])[1]]
        if got != [None] * 11 + ['deny']:
            fail(f'e2e edit streak is kept per session: {got}')
        if any(name.endswith(('.lock', '.tmp', '.stale')) for name in os.listdir(sd)):
            fail('e2e left a lock, tmp or stale file behind')


def plant_link(kind, target, link):
    """A directory junction (Windows) or symlink at link pointing at target; False, with a
    printed SKIP, when this PC cannot make one (no _winapi, an unprivileged symlink)."""
    try:
        if kind == 'junction':
            import _winapi
            _winapi.CreateJunction(target, link)
        else:
            os.symlink(target, link, target_is_directory=True)
        return True
    except (ImportError, OSError, AttributeError) as e:
        print(f'SKIP loop-guard {kind} at the state path: {e!r}')
        return False


def link_cases(fail):
    """Audit C1: a junction or symlink planted at the state path (or above it) would aim
    the prune and the write at another dir. The hook keeps no state there and gives no
    decision (it cannot count without state); the target's old package.json stays."""
    for kind, above in (('junction', False), ('junction', True), ('symlink', False)):
        with tempfile.TemporaryDirectory() as t:
            victim = os.path.join(t, 'victim')
            os.makedirs(os.path.join(victim, 'lis-loop-guard'))
            pj = os.path.join(victim, 'package.json')
            with open(pj, 'w') as f:
                f.write('{}')
            os.utime(pj, (time.time() - 30 * 3600,) * 2)
            link = os.path.join(t, 'up' if above else 'lis-loop-guard')
            if not plant_link(kind, victim, link):
                continue
            tmp = link if above else t
            env = dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp)
            try:
                p = {'session_id': 'sess-c1', 'tool_name': A[0], 'tool_input': A[1], 'cwd': t,
                     'hook_event_name': 'PreToolUse'}
                got = [run_hook(env, p)[1] for _ in range(4)]
                tag = f'{kind}{" above the state dir" if above else ""}'
                CHECKS[0] += 3
                if got != [None] * 4:
                    fail(f'link {tag}: want no decision on every call, got {got}')
                if not os.path.exists(pj):
                    fail(f'link {tag}: the old package.json was pruned')
                if sorted(os.listdir(victim)) != ['lis-loop-guard', 'package.json'] or os.listdir(
                        os.path.join(victim, 'lis-loop-guard')):
                    fail(f'link {tag}: state written in the target: {sorted(os.listdir(victim))}')
            finally:
                try:
                    os.unlink(link)
                except OSError:
                    os.rmdir(link)


def sid_cases(fail):
    """In-process: a session_id with a trailing newline gives no decision, no error and
    no state (re.match with $ accepts it; the hook needs fullmatch)."""
    CHECKS[0] += 1
    with tempfile.TemporaryDirectory() as t:
        old = g.state_dir
        g.state_dir = lambda: t
        try:
            raw = json.dumps({'session_id': 'a\n', 'tool_name': 'Read',
                              'tool_input': {}}).encode()
            got = [g.run(raw) for _ in range(4)]
            if got != [None] * 4 or os.listdir(t):
                fail(f'session_id with a trailing newline: {got} files={os.listdir(t)}')
        except Exception as e:
            fail(f'session_id with a trailing newline raised {e!r}')
        finally:
            g.state_dir = old


def old_state_case(fail):
    """A state file written before mut_repeat existed loads and the rule still works."""
    CHECKS[0] += 1
    w = {'file_path': 'src/a.ts', 'content': 'X'}
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, 'old.json')
        with open(p, 'w', encoding='ascii') as f:
            json.dump({'calls': [], 'denied': {}, 'last_mut': g.call_hash('Write', w)}, f)
        s, got = g.load(p), []
        for _ in range(2):
            d, s = g.step(s, 'Write', w)
            got.append(d[0] if d else None)
        if got != [None, 'deny']:
            fail(f'old state file without mut_repeat: {got}')
        # a mutation counter that is not a non-negative int is corrupt state: fresh window
        for bad in ('x', None, True, -5, 1.5):
            CHECKS[0] += 1
            with open(p, 'w', encoding='ascii') as f:
                json.dump({'calls': [], 'denied': {}, 'last_mut': g.call_hash('Write', w),
                           'mut_repeat': bad}, f)
            try:
                s, got = g.load(p), []
                fresh = s == g.fresh()
                for _ in range(3):
                    d, s = g.step(s, 'Write', w)
                    got.append(d[0] if d else None)
            except Exception as e:
                got, fresh = repr(e), False
            if not fresh or got != [None, None, 'deny']:
                fail(f'mut_repeat {bad!r} must load as fresh state: fresh={fresh} got={got}')


WS = 'mcp__lis-web__web_search'
WX = 'mcp__lis-web__exa_search'
WR = 'mcp__lis-web__web_read'
URL = 'https://example.com/models/small-llm'


def q(text, tool=WS):
    return (tool, {'query': text})


def rd(url, **kw):
    return (WR, dict(kw, url=url))


def after(calls):
    """State after feeding calls through step()."""
    s = g.fresh()
    for name, ti in calls:
        _, s = g.step(s, name, ti)
    return s


def run_of(calls, cls='search'):
    return after(calls)['drift_run'].get(cls)


def web_cases(fail):
    """W-21 drift rule (per class: search, read) and burst cap on searches."""
    def want(name, got, exp):
        CHECKS[0] += 1
        if got != exp:
            fail(f'{name}: want {exp} got {got}')

    words = 'chess rating assessment player skill level'.split()
    grow = [q(' '.join(['llama.cpp gguf model small llm'] + words[:i])) for i in range(6)]
    want('appending one word: drift repeats 1-2 pass, the 3rd and later deny', seq(grow),
         [None, None, None, 'deny', 'deny', 'deny'])
    s, ds = g.fresh(), []
    for name, ti in grow:
        d, s = g.step(s, name, ti)
        ds.append(d)
    r = ds[3][1] if ds[3] else ''
    CHECKS[0] += 1
    if not (r == (f'loop guard: this {WS} query is a near-repeat of the previous 3 (same '
                  'words plus a few more). Narrowing by appending words is not a new search. '
                  'Use the results you already have, change the query substantially, or '
                  'report what you found.')):
        fail(f'drift reason wording: {r!r}')
    CHECKS[0] += 1
    r4, r5 = (ds[4][1] if ds[4] else ''), (ds[5][1] if ds[5] else '')
    if not (r4 == r + ' You were already told this 1 time: do not try another variation.'
            and r5 == r + ' You were already told this 2 times: do not try another variation.'):
        fail(f'escalated drift reason on the 2nd and 3rd deny: {r4!r} {r5!r}')
    want('a drift deny changes only drift_denied', g.step(s, *grow[5])[1],
         dict(s, drift_denied={'search': 4}))
    s2 = s
    for name, ti in (q('weather forecast mexico'), q('weather forecast mexico city'),
                     q('weather forecast mexico city today'),
                     q('weather forecast mexico city today rain')):
        d, s2 = g.step(s2, name, ti)
    CHECKS[0] += 1
    if not (d and d[1] == r):
        fail(f'a reset run zeroes drift_denied (no escalation on the next chain): {d!r}')
    a, b = q('small llm for chess on a gpu'), q('weather forecast mexico city tomorrow')
    want('two unrelated queries alternating are never denied', seq([a, b] * 3), [None] * 6)
    want('reordered words are a drift repeat (Jaccard 1.0)',
         run_of([q('small llm chess rating'), q('rating chess llm small')]), 1)
    want('a query with 50% new words resets the run',
         run_of([q('small llm chess rating'), q('rating chess llm small'),
                 q('small llm cooking recipes')]), 0)
    want('9 words, 1 swapped (Jaccard 0.8 exactly) is a drift repeat',
         run_of([q('a b c d e f g h i'), q('a b c d e f g h z')]), 1)
    want('8 words, 1 swapped (Jaccard 0.78) is not a drift repeat',
         run_of([q('a b c d e f g h'), q('a b c d e f g z')]), 0)
    want('queries after an empty-token query pass', seq([q(x) for x in ('???', 'x y', 'p q', 'm n')]),
         [None] * 4)
    want('empty-token queries never drift from each other',
         seq([q(x) for x in ('???', '!!!', '...', '---', '***')]), [None] * 5)
    want('a case-only difference is a drift repeat',
         run_of([q('Small LLM Chess'), q('small llm chess')]), 1)
    # reads: one token, host + path + query string
    want('same url with another selector is a drift repeat',
         run_of([rd(URL), rd(URL, selector='main')], 'read'), 1)
    want('same url read 4 ways: the 3rd drift repeat denies',
         seq([rd(URL), rd(URL, selector='main'), rd(URL, engine='browser'), rd(URL, fresh=True)]),
         [None, None, None, 'deny'])
    s, ds = g.fresh(), []
    for name, ti in (rd(URL), rd(URL, selector='main'), rd(URL, engine='browser'),
                     rd(URL, fresh=True), rd(URL, wait_for='main')):
        d, s = g.step(s, name, ti)
        ds.append(d)
    rr = (f'loop guard: this {WR} fetches the same page as the previous 3 reads (same host, '
          'path and query). Re-reading it with other options returns the same content. Use what '
          'you already have, read a different page, or report what you found.')
    CHECKS[0] += 1
    if not (ds[3] and ds[3][1] == rr and ds[4] and ds[4][1] == rr + (
            ' You were already told this 1 time: do not try another variation.')):
        fail(f'read drift reason wording: {ds[3]!r} {ds[4]!r}')
    want('same url with a #fragment or upper case is a drift repeat',
         run_of([rd(URL), rd(URL.upper() + '#specs')], 'read'), 1)
    for name, u1, u2, exp in (
            ('a trailing / is the same page', 'https://example.com/page', 'https://example.com/page/', 1),
            ('a percent-encoded path is the same page', 'https://example.com/%70age',
             'https://example.com/page', 1),
            ('query parameter order is the same page', 'https://example.com/p?b=2&a=1',
             'https://example.com/p?a=1&b=2', 1),
            ('?page=1 and ?page=2 are different pages', 'https://example.com/p?page=1',
             'https://example.com/p?page=2', 0)):
        want(name, run_of([rd(u1), rd(u2)], 'read'), exp)
    try:
        got = seq([rd('http://[::1', selector=f'#s{i}') for i in range(4)])
    except Exception as e:
        got = repr(e)
    want('a malformed url falls back to its text: the 4th read is a drift deny, no raise', got,
         [None, None, None, 'deny'])
    want('sibling urls are not drift repeats',
         seq([rd(f'https://example.com/models/{m}') for m in ('a', 'b', 'c', 'd', 'e')]),
         [None] * 5)
    want('?page=2..5 are not drift repeats', seq([rd(f'{URL}?page={i}') for i in range(2, 6)]),
         [None] * 4)
    want('the same path on another host is not a drift repeat',
         run_of([rd(URL), rd(URL.replace('example.com', 'example.org'))], 'read'), 0)
    want('a read without a url string falls back to the canonical JSON',
         run_of([(WR, {'link': 'x'}), (WR, {'link': 'y'})], 'read'), 0)
    want('reads and searches keep separate classes',
         after([q('small llm'), rd(URL), q('small llm chess'), rd(URL, selector='main')])['drift_run'],
         {'search': 1, 'read': 1})
    want('exa_search after two drifting web_search calls is denied (class keying)',
         seq(grow[:3] + [q(grow[3][1]['query'], WX)]), [None, None, None, 'deny'])
    bash = ('Bash', {'command': 'ls models'})
    s = after([grow[0], grow[1], bash, grow[2], bash])
    want('a Bash call between drift repeats keeps drift_run', s['drift_run'], {'search': 2})
    want('a Bash call resets web_run', s['web_run'], 0)
    d = g.step(s, *grow[3])[0]
    want('drift repeats across Bash calls: the 3rd denies', d[0] if d else None, 'deny')
    rep = q('small llm for chess')
    s, ds = g.fresh(), []
    for name, ti in [rep] * 4:
        d, s = g.step(s, name, ti)
        ds.append(d)
    want('an exact repeated search: the existing rule denies the 4th',
         [d[0] if d else None for d in ds], [None, None, None, 'deny'])
    CHECKS[0] += 1
    if not (ds[3] and ds[3][1].startswith(f'loop guard: this exact {WS} call was made 3 times')):
        fail(f'an exact repeat must get the exact-repeat reason: {ds[3]!r}')
    want('an exact-repeat deny keeps drift_run and web_run',
         (s.get('drift_run'), s.get('web_run')), ({'search': 2}, 3))
    # burst cap: searches only
    distinct = [q(f'topic{i} subject{i} angle{i}') for i in range(41)]
    want('20 distinct searches pass, the 21st denies', seq(distinct[:21]), [None] * 20 + ['deny'])
    s, ds = g.fresh(), []
    for name, ti in distinct[:22]:
        d, s = g.step(s, name, ti)
        ds.append(d)
    CHECKS[0] += 1
    rb = ds[20][1] if ds[20] else ''
    if rb != ('loop guard: 20 searches in a row without acting on any result. Stop '
              'searching: summarize what you found or use a result.'):
        fail(f'burst reason wording: {rb!r}')
    want('a denied burst call does not count', s['web_run'], 20)
    reads = [rd(f'https://example.com/docs/page{i}') for i in range(25)]
    want('1 search + 25 reads never deny', seq(distinct[:1] + reads), [None] * 26)
    want('reads do not count toward the burst', after(reads + distinct[:1])['web_run'], 1)
    want('an allowed read resets web_run', after(distinct[:1] + reads)['web_run'], 0)
    # 42 web calls cross the web budget: a new user message (which keeps web_run) between
    s, ds = g.prompt_reset(after(distinct[:20] + reads[:1])), []
    for name, ti in distinct[20:41]:
        d, s = g.step(s, name, ti)
        ds.append(d)
    want('20 searches, a read, 20 more searches pass; the 21st after the read denies (burst)',
         [d and d[1] for d in ds], [None] * 20 + [g.burst_reason()])
    # a denied read (exact repeat, or drift) does not reset the run: the next search denies
    s = after(distinct[:20])
    s = dict(s, calls=s['calls'][-9:] + [g.call_hash(*reads[0])] * 3)
    d, s = g.step(s, *reads[0])
    want('an exact-repeat-denied read is denied and keeps web_run',
         (d[0] if d else None, s['web_run']), ('deny', 20))
    want('after an exact-repeat-denied read the next search denies',
         (g.step(s, *distinct[20])[0] or [None])[0], 'deny')
    s = after([rd(URL), rd(URL, selector='main'), rd(URL, engine='browser')] + distinct[:20])
    d, s = g.step(s, *rd(URL, fresh=True))
    want('a drift-denied read is denied and keeps web_run',
         (d[0] if d else None, s['web_run']), ('deny', 20))
    want('after a drift-denied read the next search denies',
         (g.step(s, *distinct[20])[0] or [None])[0], 'deny')
    mixed = []
    for i in range(30):
        if i and i % 10 == 0:
            mixed.append(other(i))
        mixed.append(distinct[i])
    want('30 distinct searches with a Read every 10 never deny', seq(mixed), [None] * 32)
    edit = ('Edit', {'file_path': 'notes.md', 'old_string': 'a', 'new_string': 'b'})
    wait = ('Bash', {'command': 'sleep 5'})
    for name, tool in (('an Edit', edit), ('a poll', wait),
                       ('a lookalike tool (fullmatch)', ('mcp__lis-web__web_search_x', {'query': 'x'}))):
        want(f'{name} resets web_run', after(distinct[:20] + [tool])['web_run'], 0)
    want('tool classes',
         [g.web_class(t) for t in ('WebSearch', 'WebFetch', WS, WX, 'mcp__lis-web__jina_search', WR,
                                   'mcp__lis-web__web_read_tweet', 'mcp__x__web_read', 'Read',
                                   'mcp__lis-web__web_search_x', 'mcp__lis-web__web_read_x')],
         ['search', 'read', 'search', 'search', 'search', 'read', 'read', 'read', None, None, None])


def web_state_case(fail):
    """W-21 state: old files without the new keys load; corrupt values load as fresh."""
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, 'old.json')
        base = {'calls': [], 'denied': {}, 'last_mut': None, 'mut_repeat': 0}
        CHECKS[0] += 1
        with open(p, 'w', encoding='ascii') as f:
            json.dump(base, f)
        s = g.load(p)
        if s != g.fresh():
            fail(f'state without the W-21 keys must load with defaults: {s!r}')
        CHECKS[0] += 1
        s = after([q('small llm'), q('small llm chess'), q('small llm chess gpu'),
                   q('small llm chess gpu cpu'), rd(URL)])
        g.save(p, s)
        if g.load(p) != s or s['drift_denied'] != {'search': 1, 'read': 0}:
            fail(f'W-21 state must round-trip through save and load: {s!r}')
        CHECKS[0] += 1
        s = after([('Write', {'file_path': 'n\u00e9.md', 'content': 'x'})])
        g.save(p, s)
        if g.load(p) != s or s['edit_run'] != 1:
            fail(f'edit streak state must round-trip through save and load: {s!r}')
        # the first W-21 build wrote drift_run as one int and drift_prev keyed by tool name
        bads = [('first-build shape', {'drift_prev': {WS: ['llm', 'small']}, 'drift_run': 1,
                                       'web_run': 2})]
        for key in ('drift_run', 'drift_denied'):
            bads += [(key, {key: v}) for v in ('x', None, True, -5, {'search': -1},
                                               {'search': True})]
        bads += [('web_run', {'web_run': v}) for v in ('x', None, True, -5)]
        bads += [('web_total', {'web_total': v}) for v in ('x', None, True, -5, 1.5)]
        bads += [('budget_denied', {'budget_denied': v}) for v in ('x', None, True, -5, 1.5)]
        bads += [('edit_run', {'edit_run': v}) for v in ('x', None, True, -5)]
        bads += [('edit_path', {'edit_path': v}) for v in (5, True, ['a'])]
        bads += [('drift_prev', {'drift_prev': v}) for v in ('x', None, True, -5,
                                                            {'search': 'small llm'},
                                                            {'search': [1]})]
        for key, bad in bads:
            CHECKS[0] += 1
            with open(p, 'w', encoding='ascii') as f:
                json.dump(dict(base, calls=['abc'], **bad), f)
            try:
                fresh = g.load(p) == g.fresh()
            except Exception as e:
                fresh = repr(e)
            if fresh is not True:
                fail(f'{key} {bad!r} must load as fresh state: {fresh}')


def budget_cases(fail):
    """Web budget (2026-12-09: 118 calls in one message): WEB_BUDGET allowed web calls
    (searches and reads together) per user message, then every web call is denied. Used on
    the real module and on the WEB_BUDGET mutants."""
    def want(name, got, exp):
        CHECKS[0] += 1
        if got != exp:
            fail(f'{name}: want {exp} got {got}')

    # alternating distinct searches and reads: no drift, no burst, no exact repeat
    alt = [q(f'topic{i} subject{i} angle{i}') if i % 2 == 0 else rd(f'https://example.com/docs/page{i}')
           for i in range(60)]
    srch, read = q('fresh query never seen'), rd('https://example.org/never/read')
    want('40 mixed searches and reads pass, the 41st (a search) is denied',
         seq(alt[:40] + [srch]), [None] * 40 + ['deny'])
    want('40 mixed searches and reads pass, the 41st (a read) is denied',
         seq(alt[:40] + [read]), [None] * 40 + ['deny'])
    want('39 then one more pass', seq(alt[:39] + [read]), [None] * 40)
    want('reads alone count: 40 distinct reads pass, the 41st denied',
         seq([rd(f'https://example.com/r/{i}') for i in range(41)]), [None] * 40 + ['deny'])
    s = after(alt[:40])
    want('web_total counts every allowed search and read', s['web_total'], 40)
    d, s2 = g.step(s, *srch)
    want('budget reason wording', d and d[1],
         'loop guard: the web budget for this message (40 searches and page reads) is spent. '
         'Answer now from what the earlier results gave and mark what is missing as '
         'UNVERIFIED. The user can ask for more research in a new message.')
    want('a budget deny changes no state', s2, s)
    # the budget acts before every other rule and changes no state: from web_total 40, a
    # call another rule would deny gets the budget reason, denied and drift_denied kept
    x = q('repeat me exactly')
    words = 'chess rating assessment player skill level'.split()
    grow = [q(' '.join(['llama.cpp gguf model small llm'] + words[:i])) for i in range(6)]
    distinct = [q(f'topic{i} subject{i} angle{i}') for i in range(41)]
    reads = [rd(f'https://example.com/r/{i}') for i in range(20)]
    # each state already holds a denial by that rule (denied, drift_denied, web_run 20)
    # (36 + 3 allowed = 39, the 4th denied by the rule, one read makes 40)
    one = rd('https://example.org/held/read')
    for name, calls, nxt, other_rule, held in (
            ('an exact repeat', alt[:36] + [x] * 4 + [one], x, 'this exact',
             lambda s: s['denied'] == {g.call_hash(*x): 1}),
            ('a drift repeat', alt[:36] + grow[:4] + [one], grow[4], 'near-repeat',
             lambda s: s['drift_denied'].get('search') == 1 and s['drift_run']['search'] == 2),
            ('a burst search', reads + distinct[:21], distinct[21], 'searches in a row',
             lambda s: s['web_run'] == 20)):
        sb = after(calls)
        want(f'{name}: the state before holds a denial by that rule', held(sb), True)
        old = g.WEB_BUDGET
        g.WEB_BUDGET = 10 ** 9
        try:
            would = (g.step(sb, *nxt)[0] or [None, ''])[1]
        finally:
            g.WEB_BUDGET = old
        d, s2 = g.step(sb, *nxt)
        want(f'at the budget {name} (another rule would deny it) gets the budget reason and '
             'changes no state (denied, drift_denied, web_run kept)',
             (sb['web_total'], other_rule in would, d and d[1], s2),
             (40, True, g.budget_reason(), sb))
    CHECKS[0] += 1
    if not (d and d[1].isascii()):
        fail(f'budget reason must be ASCII: {d!r}')
    for name, tool in (('a Read', other(1)), ('a Bash call', T), ('a Glob', A),
                       ('an Edit', ('Edit', {'file_path': 'n.md', 'old_string': 'a', 'new_string': 'b'})),
                       ('a poll', ('Bash', {'command': 'sleep 5'})),
                       ('a lookalike tool (fullmatch)', ('mcp__lis-web__web_search_x', {'query': 'x'}))):
        d, s3 = g.step(s, *tool)
        want(f'at the budget {name} passes and leaves the count', (d, s3['web_total']), (None, 40))
        want(f'after {name} the next web call is still denied',
             (g.step(s3, *srch)[0] or [None])[0], 'deny')
    want('denied calls do not count: 5 denials leave web_total at 40',
         after(alt[:40] + [srch, read] * 3)['web_total'], 40)
    want('burst-denied searches do not count', after(distinct[:25])['web_total'], 20)
    want('exact-repeat-denied searches do not count',
         after([q('small llm for chess')] * 6)['web_total'], 3)
    # a call another rule denies does not count either: 36 + 3 drifting searches = 39,
    # the drift deny keeps 39, so one more read passes and only then the budget denies
    s = after(alt[:36] + grow[:3])
    d, s = g.step(s, *grow[3])
    want('a drift-denied search at 39 is a drift deny and keeps web_total',
         (d and d[1].startswith('loop guard: this '), d and 'near-repeat' in d[1], s['web_total']),
         (True, True, 39))
    d1, s = g.step(s, *read)
    d2, s = g.step(s, *srch)
    want('then one read passes (40) and the next web call is a budget deny',
         (d1, d2 and d2[1]), (None, g.budget_reason()))
    # reset: only a new user message
    s = g.prompt_reset(after(alt[:40]))
    want('UserPromptSubmit restarts the count', s['web_total'], 0)
    want('after a new message 40 more pass, the 41st denied',
         seq_from(s, alt[20:60] + [srch]), [None] * 40 + ['deny'])
    # rules under the budget decide as before (the budget only acts from WEB_BUDGET on)
    old = g.WEB_BUDGET
    under ={'grow': grow, 'burst': distinct[:22], 'reads 4 ways': [rd(URL), rd(URL, selector='main'),
                                                                   rd(URL, engine='browser'), rd(URL, fresh=True)],
             'exact repeat': [q('small llm for chess')] * 5, 'mixed': alt[:40]}
    base = {}
    g.WEB_BUDGET = 10 ** 9
    try:
        base = {k: seq(v) for k, v in under.items()}
    finally:
        g.WEB_BUDGET = old
    for k, v in under.items():
        want(f'under the budget, {k}: the same decisions as with no budget', seq(v), base[k])
    want('a burst deny under the budget keeps the burst reason',
         (g.step(after(distinct[:20]), *distinct[20])[0] or [None, None])[1], g.burst_reason())


def budget_stop_cases(fail):
    """Budget stop (audit 2026-12-09): budget denials have their own count (budget_denied),
    not deny_run, so a parallel batch that crosses the budget does not end the turn at the
    5th denial; the turn ends at the budget denial after BUDGET_STOP_AFTER in a row, with
    the budget stop reason. Mixed rule: each count sees only its own denials (a budget
    denial leaves deny_run, any other denial leaves budget_denied); a call that passes, a
    stop of either kind, or UserPromptSubmit starts both again. Used on the real module
    and on the BUDGET_STOP_AFTER mutants."""
    def want(name, got, exp):
        CHECKS[0] += 1
        if got != exp:
            fail(f'{name}: want {exp} got {got}')

    alt = [q(f'topic{i} subject{i} angle{i}') if i % 2 == 0 else rd(f'https://example.com/docs/page{i}')
           for i in range(60)]
    web = [q(f'later query {i} {i}') if i % 2 == 0 else rd(f'https://example.org/later/{i}')
           for i in range(30)]
    full = after(alt[:40])

    def run(calls, s):
        out = []
        for name, ti in calls:
            d, s = g.guard(s, name, ti)
            out.append(d)
        return out, s

    ds, s = run(web[:7], after(alt[:38]))
    want('a 7-call parallel batch from web_total 38: 2 pass, 5 budget denials, no stop',
         [(d[1] == g.budget_reason(), d[2]) if d else None for d in ds],
         [None, None] + [(True, None)] * 5)
    want('after the batch: budget_denied 5, deny_run 0', (s['budget_denied'], s['deny_run']), (5, 0))
    want('8 budget denials in a row do not stop', stops(web[:8], full), [])
    want('the 9th budget denial in a row stops', stops(web[:9], full), [8])
    ds, s = run(web[:9], full)
    want('the 9th is still the budget deny, with the budget stop reason',
         (ds[8][0], ds[8][1], ds[8][2]) if ds[8] else None,
         ('deny', g.budget_reason(),
          'loop guard: ended the turn. The web budget for this message (40 searches and page '
          'reads) is spent, and the model kept calling web tools instead of answering (9 web '
          'calls denied in a row). Send a new message to continue, for example "answer from '
          'what you have".'))
    want('budget stop reason is ASCII and not the repeat stop reason',
         bool(ds[8] and ds[8][2] and ds[8][2].isascii() and 'kept repeating' not in ds[8][2]),
         True)
    want('after a budget stop both counts are 0', (s['budget_denied'], s['deny_run']), (0, 0))
    want('the run starts again after a budget stop', stops(web[:18], full), [8, 17])
    want('an allowed non-web call resets the budget count',
         stops(web[:8] + [other(1)] + web[8:16], full), [])
    want('an allowed non-web call resets it (the 9th after it stops)',
         stops(web[:8] + [other(1)] + web[8:17], full), [17])
    want('an allowed poll resets it too',
         stops(web[:8] + [('Bash', {'command': 'sleep 1'})] + web[8:16], full), [])
    s8 = run(web[:8], full)[1]
    want('UserPromptSubmit resets the budget count', g.prompt_reset(s8)['budget_denied'], 0)
    # mixed: a Glob loop (exact repeat, a non-web deny) interleaved with budget denials
    want('budget denials do not add to deny_run: 4 repeat denials and 4 budget denials '
         'interleaved do not stop; the 5th repeat denial stops with the repeat reason',
         stops([A] * 3 + [A, web[0]] * 4 + [A], full), [11])
    ds, s = run([A] * 3 + [A, web[0]] * 4 + [A], full)
    want('the mixed stop is the repeat stop',
         bool(ds[11] and ds[11][2] and 'kept repeating' in ds[11][2]), True)
    d, s = g.guard(dict(full, deny_run=g.STOP_AFTER), *web[0])
    want('a budget denial at deny_run STOP_AFTER: no stop, deny_run kept, budget_denied 1',
         (d[2] if d else 'pass', s['deny_run'], s['budget_denied']), (None, g.STOP_AFTER, 1))
    d, s = g.guard(dict(full, budget_denied=g.BUDGET_STOP_AFTER, calls=[g.call_hash(*A)] * 3), *A)
    want('a repeat denial at budget_denied BUDGET_STOP_AFTER: no stop, budget_denied kept',
         (d[2] if d else 'pass', s['budget_denied'], s['deny_run']), (None, g.BUDGET_STOP_AFTER, 1))
    d, s = g.guard(s, *web[0])
    want('and the next budget denial stops (other denials neither add nor reset)',
         bool(d and d[2] and 'web budget' in d[2]), True)
    want('after that budget stop both counts are 0', (s['budget_denied'], s['deny_run']), (0, 0))
    # either stop clears both counts, from a state where the other count is not 0
    d, s = g.guard(dict(full, budget_denied=g.BUDGET_STOP_AFTER, deny_run=3), *web[0])
    want('a budget stop from deny_run 3: a budget stop, then both counts 0',
         (bool(d and d[2] and 'web budget' in d[2]), s['budget_denied'], s['deny_run']),
         (True, 0, 0))
    d, s = g.guard(dict(full, deny_run=g.STOP_AFTER, budget_denied=5,
                        calls=[g.call_hash(*A)] * 3), *A)
    want('a STOP_AFTER stop from budget_denied 5: the repeat stop, then both counts 0',
         (bool(d and d[2] and 'kept repeating' in d[2]), s['budget_denied'], s['deny_run']),
         (True, 0, 0))


def seq_from(s, calls):
    out = []
    for name, ti in calls:
        d, s = g.step(s, name, ti)
        out.append(d[0] if d else None)
    return out


def budget_state_case(fail):
    """web_total and budget_denied: a state file without them (older version) loads with its
    windows and 0."""
    CHECKS[0] += 3
    h = g.call_hash(*A)
    old = dict(g.fresh(), calls=[h] * 3, denied={h: 1}, web_run=4)
    del old['web_total']
    del old['budget_denied']
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, 'old.json')
        with open(p, 'w', encoding='ascii') as f:
            json.dump(old, f)
        s = g.load(p)
        if (s['calls'], s['web_run'], s['web_total']) != ([h] * 3, 4, 0):
            fail(f'a state file without web_total loads with its windows and 0: {s!r}')
        if s.get('budget_denied') != 0:
            fail(f'a state file without budget_denied loads with 0: {s!r}')
        d, s = g.step(s, *q('a new query here'))
        if d or s['web_total'] != 1:
            fail(f'and a web call then counts from 0: {d!r} {s.get("web_total")}')


def budget_e2e(fail):
    """The hook as Claude Code runs it: 40 web calls pass, the 41st is denied; a PostToolUse,
    Stop or SessionStart event does not reset the count; UserPromptSubmit does."""
    CHECKS[0] += 5
    with tempfile.TemporaryDirectory() as t:
        env = dict(os.environ, TEMP=t, TMP=t, TMPDIR=t)

        def hook(ev, tool=None, raw=False):
            p = {'session_id': 'b1', 'cwd': t, 'hook_event_name': ev}
            if tool:
                p.update(tool_name=tool[0], tool_input=tool[1])
            if ev == 'PostToolUse':
                p['tool_response'] = sh(LIST)
            r = subprocess.run([sys.executable, '-I', HOOK], input=json.dumps(p).encode(),
                               capture_output=True, env=env, timeout=20)
            out = r.stdout.decode('ascii', 'replace').strip()
            if raw:
                return json.loads(out) if out else None
            return json.loads(out)['hookSpecificOutput'].get('permissionDecision') if out else None

        alt = [q(f'topic{i} subject{i} angle{i}') if i % 2 == 0 else rd(f'https://example.com/d/{i}')
               for i in range(41)]
        got = [hook('PreToolUse', c) for c in alt]
        if got != [None] * 40 + ['deny']:
            fail(f'e2e budget: 40 pass, the 41st denied: {got}')
        got = [hook(ev, alt[0]) for ev in ('PostToolUse', 'Stop', 'SessionStart', 'PreCompact')]
        got.append(hook('PreToolUse', rd('https://example.com/other')))
        if got[-1] != 'deny':
            fail(f'e2e budget: other events do not reset the count: {got}')
        hook('UserPromptSubmit')
        got = hook('PreToolUse', rd('https://example.com/after-new-message'))
        if got is not None:
            fail(f'e2e budget: after UserPromptSubmit a web call passes: {got}')
        # spend the new message's budget (1 used), then 9 web calls: 8 plain budget
        # denials, the 9th also ends the turn with the budget stopReason
        for c in alt[1:40]:
            hook('PreToolUse', c)
        outs = [hook('PreToolUse', rd(f'https://example.net/x{i}'), raw=True) for i in range(9)]
        plain = [o and 'continue' not in o
                 and o['hookSpecificOutput']['permissionDecisionReason'] == g.budget_reason()
                 for o in outs[:8]]
        if plain != [True] * 8:
            fail(f'e2e budget: 8 budget denials with no stop: {outs[:8]}')
        last = outs[8] or {}
        if not (last.get('continue') is False and 'web budget' in last.get('stopReason', '')
                and last['hookSpecificOutput']['permissionDecision'] == 'deny'):
            fail(f'e2e budget: the 9th budget denial ends the turn with the budget reason: {last}')


# Output repeat (PostToolUse). LIST is a 13-line listing of about 560 characters, as in the
# 2026-12-07 loop; short() is a result under OUT_MIN_LEN characters of text.
LIST = '\n'.join(f'-rw-r--r-- 1 node node {1000 + i:5} Dec  7 10:{i:02d} src/file{i:02d}.js'
                 for i in range(13))


def sh(text):
    return {'stdout': text, 'stderr': '', 'interrupted': False, 'isImage': False}


def bash(cmd):
    return ('Bash', {'command': cmd})


def levels(items, s=None):
    """Feed items through guard() and, for a call that passes, post(). An item is
    (name, input, result) or the string 'prompt' (a new user message). Returns one entry
    per call: 'warn', 'stop', None, or 'denied' (PreToolUse denied it: no PostToolUse)."""
    s, out = s or g.fresh(), []
    for it in items:
        if it == 'prompt':
            s = g.prompt_reset(s)
            continue
        name, ti, resp = it
        d, s = g.guard(s, name, ti)
        if d:
            out.append('denied')
            continue
        d, s = g.post(s, name, ti, resp)
        out.append(None if not d else ('stop' if d[2] else 'warn'))
    return out


def same_out(n, resp=None, base='ls -la src'):
    """n different Bash calls that all return resp (LIST by default)."""
    return [bash(f'{base} | sort -k{i + 1}') + (resp or sh(LIST),) for i in range(n)]


def out_cases(fail):
    """The output-repeat rule on the pure functions. Used on the real module and on the
    OUT_* constant mutants."""
    def want(name, got, exp):
        CHECKS[0] += 1
        if got != exp:
            fail(f'{name}: want {exp} got {got}')

    want('different shell calls, one result: note from the 3rd, stop at the 8th',
         levels(same_out(10)), [None, None] + ['warn'] * 5 + ['stop', None, None])
    want('after a stop the count starts again', levels(same_out(11))[-1], 'warn')
    # only Bash/PowerShell calls stop (audit 2026-12-07: six different Greps that return one
    # file are ordinary exploration); every other tool gets the note at most
    path = 'C:/w/projects/inventory-service/src/inventory/stock_levels_and_reservations.py'
    one = {'mode': 'files_with_matches', 'filenames': [path], 'numFiles': 1}
    three = {'mode': 'files_with_matches', 'numFiles': 3,
             'filenames': ['src/inventory/stock_levels.py', 'src/inventory/api.py',
                           'tests/test_stock.py']}
    globbed = {'filenames': ['src/a/module_one.py', 'src/a/module_two.py', 'src/a/__init__.py'],
               'numFiles': 3, 'truncated': False}
    lic = '# Copyright 2026 Example Corp. Licensed under the Apache License 2.0.\n' * 3
    for k in (6, 12):
        for name, items in (
                ('Greps returning one absolute path',
                 [('Grep', {'pattern': f'def f{i}'}, one) for i in range(k)]),
                ('Greps returning the same three files',
                 [('Grep', {'pattern': f'p{i}', 'path': 'src'}, three) for i in range(k)]),
                ('Globs returning one list',
                 [('Glob', {'pattern': f'src/**/{i}*'}, dict(globbed, durationMs=i))
                  for i in range(k)]),
                ('Reads of identical files',
                 [('Read', {'file_path': f'/w/pkg{i}/LICENSE'},
                   {'type': 'text', 'file': {'filePath': f'/w/pkg{i}/LICENSE', 'content': lic,
                                             'numLines': 3, 'startLine': 1, 'totalLines': 3}})
                  for i in range(k)]),
                ('web_read of different pages with one long result',
                 [('mcp__lis-web__web_read', {'url': f'https://example.com/p{i}'},
                   [{'type': 'text', 'text': lic}]) for i in range(k)])):
            want(f'{k} different {name}: never a stop', 'stop' in levels(items), False)
    want('different Greps returning one absolute path: notes from the 3rd (a note only)',
         levels([('Grep', {'pattern': f'def f{i}'}, one) for i in range(12)]),
         [None, None] + ['warn'] * 10)
    mixed = [('Grep', {'pattern': f'g{i}'}, sh(LIST)) for i in range(4)] + same_out(8)
    want('4 Greps and 7 shell calls with one result: no stop; the 8th shell call stops',
         levels(mixed[:11]) + levels(mixed)[-1:], [None, None] + ['warn'] * 9 + ['stop'])
    s = g.fresh()
    got = []
    for i in range(8):
        d, s = g.post(s, 'Bash', {'command': 'npm run build', 'description': f'build {i}'},
                      sh(LIST))
        got.append(d)
    want('same command, reworded description, counts once: 8 runs, no note, no stop', got,
         [None] * 8)
    # 2026-12-07 shape: a 4-call cycle with results of about 13, 56, 13 and 560 characters;
    # the listing comes from a different command every cycle and is never consecutive.
    cycle = []
    for i in range(10):
        cycle += [bash(f'wc -l src/*.js | tail -{i + 1}') + (sh(' 13 total'),),
                  bash(f'ls src | head -{i + 20} | wc -c') + (sh('x' * 50),),
                  bash('tail -1 src/notes.txt') + (sh('last line here'),),
                  bash(f'ls -la src/ | grep -v "^total" | head -{i + 13}') + (sh(LIST),)]
    got = levels(cycle)
    want('12-07 shape: the listing calls get notes from the 3rd cycle and a stop at the 8th',
         got[3::4], [None, None] + ['warn'] * 5 + ['stop', None, None])
    want('12-07 shape: the short results never count',
         [x for i, x in enumerate(got) if i % 4 != 3 and x not in (None, 'denied')], [])
    # window: 2 matching results, then other results; the window holds OUT_WINDOW
    others = [bash(f'cat f{i}.txt') + (sh(f'{i:03d}' * 30),) for i in range(11)]
    two = same_out(2)
    third = same_out(3)[2:]
    want('2 matching results and 10 others: the 3rd matching call gets a note',
         levels(two + others[:10] + third)[-1], 'warn')
    want('2 matching results and 11 others: the first slid out, no note',
         levels(two + others[:11] + third)[-1], None)
    # length floor, measured on the text of the result
    for n, exp in ((63, None), (64, 'warn')):
        want(f'a {n}-character result from 3 different calls', levels(same_out(3, sh('y' * n)))[-1],
             exp)
    want('metadata keys do not count toward the length',
         levels(same_out(3, {'mode': 'files_with_matches', 'filenames': [], 'numFiles': 0,
                             'filePath': 'C:/w/' + 'p' * 80, 'durationMs': 7}))[-1], None)
    # traps
    for name, resp in (('empty output', sh('')), ('not found', sh('not found')),
                       ('a count', {'mode': 'count', 'numFiles': 1, 'numMatches': 24,
                                    'content': '24', 'filenames': []}),
                       ('an empty Grep', {'mode': 'files_with_matches', 'filenames': [],
                                          'numFiles': 0}),
                       ('a separator line', sh('===\n===\n==='))):
        want(f'trap, short result from 10 different calls ({name}): no note',
             levels(same_out(10, resp)), [None] * 10)
    want('trap, the same call re-run is one call, never more (PreToolUse denies the 4th)',
         levels([bash('npm test') + (sh(LIST),)] * 5), [None, None, None, 'denied', 'denied'])
    tests = [bash(c) + (sh(LIST),) for c in ('npm test', 'node --test', 'npm test -- --verbose',
                                             'npx vitest run src', 'node --test src/')]
    edits = [('Edit', {'file_path': 'src/a.js', 'old_string': f'a{i}', 'new_string': f'b{i}'},
              {'filePath': 'src/a.js', 'oldString': f'a{i}', 'newString': f'b{i}',
               'structuredPatch': [], 'userModified': False}) for i in range(4)]
    want('trap, different test commands with the same failure, an Edit between each: no note',
         levels([tests[0], edits[0], tests[1], edits[1], tests[2], edits[2], tests[3]]),
         [None] * 7)
    want('without the Edits the 3rd different test command gets a note',
         levels(tests[:3]), [None, None, 'warn'])
    want('trap, a Write between clears too',
         levels(tests[:2] + [('Write', {'file_path': 'a', 'content': 'b'}, {'type': 'update'})]
                + tests[2:4]), [None] * 5)
    want('a mutation result never counts, even when identical',
         levels([('Write', {'file_path': f'f{i}', 'content': 'x'}, sh(LIST)) for i in range(6)]),
         [None] * 6)
    for key in ('staleReadFileStateHint', 'bashEditDiff'):
        sed = bash('sed -i s/a/b/ src/a.js') + (dict(sh(''), **{key: 'src/a.js changed'}),)
        want(f'trap, a Bash result with {key} (sed -i) clears the window',
             levels(tests[:2] + [sed] + tests[2:4]), [None] * 5)
    want('a falsy change key does not clear',
         levels(tests[:2] + [bash('true') + (dict(sh(''), staleReadFileStateHint=''),)]
                + tests[2:3]), [None, None, None, 'warn'])
    polls = [bash(f'sleep {i}; cat out.log') + (sh(LIST),) for i in range(1, 8)]
    want('trap, polls (wait word) with one result: no note', levels(polls), [None] * 7)
    want('trap, BashOutput and TaskOutput with one result: no note',
         levels([(t, {'bash_id': f'b{i}'}, sh(LIST)) for i in range(4)
                 for t in ('BashOutput', 'TaskOutput')]), [None] * 8)
    want('trap, a new user message clears the window',
         levels(same_out(2) + ['prompt'] + same_out(4)[2:]), [None] * 4)
    reads = [('Read', {'file_path': 'src/big.js', 'offset': o, 'limit': 100},
              {'type': 'text', 'file': {'filePath': 'src/big.js', 'content': f'{o}' * 200,
                                        'numLines': 100, 'startLine': o, 'totalLines': 900}})
             for o in range(1, 900, 100)]
    want('trap, a Read at different offsets: no note', levels(reads), [None] * 9)
    err = [{'type': 'text', 'text': 'Error: fetch failed (HTTP 403)'}]
    want('trap, web_read of different pages with one short error: no note',
         levels([('mcp__lis-web__web_read', {'url': f'https://example.com/p{i}'}, err)
                 for i in range(8)]), [None] * 8)
    want('a string result (not an object or list) never counts',
         levels(same_out(4, 'x' * 500)), [None] * 4)
    want('durationMs is not part of the result',
         levels([bash(f'ls {i}') + (dict(sh(LIST), durationMs=i),) for i in range(3)])[-1], 'warn')
    want('reordered keys are one result',
         levels([bash(f'ls {i}') + ({'b': LIST, 'a': 'z'} if i % 2 else {'a': 'z', 'b': LIST},)
                 for i in range(3)])[-1], 'warn')
    # hash: the whole result plus its length; never the text
    big = 'q' * (65536 + 500)
    CHECKS[0] += 1
    if g.out_hash(sh(big + 'A')) == g.out_hash(sh(big + 'B')):
        fail('results that differ only after 65,536 characters must give different hashes')
    CHECKS[0] += 1
    if g.out_hash(sh(big + 'A')) == g.out_hash(sh(big + 'AB')) or g.out_hash(sh('A')) == g.out_hash(
            sh('B')):
        fail('another length, or another short text, must give another hash')
    s = g.fresh()
    for name, ti, resp in same_out(2):
        _, s = g.post(s, name, ti, resp)
    CHECKS[0] += 1
    if not (len(s['outs']) == 2 and all(re.fullmatch(r'[0-9a-f]{16}:\d+', o)
                                        and re.fullmatch(r'[0-9a-f]{16}', c) and k == 'sh'
                                        for o, c, k in s['outs'])
            and 'node' not in json.dumps(s)):
        fail(f'the state keeps hashes and lengths only: {s["outs"]}')
    busy = dict(g.fresh(), deny_run=2, calls=['a' * 16], edit_run=3, web_run=1)
    want('post changes only outs', dict(g.post(busy, *same_out(1)[0])[1], outs=None),
         dict(busy, outs=None))
    two = dict(g.fresh(), outs=[[g.out_hash(sh(LIST)), 'a' * 16, 'sh'],
                                [g.out_hash(sh(LIST)), 'b' * 16, 'sh']])
    want('a mutation result is not counted and changes nothing in post',
         g.post(two, 'Write', {'file_path': 'x', 'content': 'y'}, sh(LIST)), (None, two))
    # reasons
    s, ds = g.fresh(), []
    for name, ti, resp in same_out(8):
        d, s = g.post(s, name, ti, resp)
        ds.append(d)
    want('decision n and shell n', [d and d[3:5] for d in ds],
         [None, None] + [(i, i) for i in range(3, 9)])
    note = ('loop guard: this Bash result is identical to the result of 2 other different '
            'tool calls among the last 12 results. A different command that reads the same '
            'thing returns the same output. Use this result: answer from it, change '
            'approach, or report what blocks you in one paragraph.')
    want('note wording at 3', ds[2] and ds[2][1:3],
         (note + ' The turn ends if 5 more different shell commands return it.', None))
    want('note wording at 7 ends with one more command',
         ds[6] and ds[6][1].endswith(' The turn ends if 1 more different shell command '
                                     'returns it.'), True)
    want('stop wording',
         ds[7] and ds[7][1:3],
         ('loop guard: ended the turn. 8 different shell commands returned the identical '
          'result (the last one Bash) and the model kept making them. Send a new message to '
          'continue.',) * 2)
    want('a stop clears the result window', s['outs'], [])
    s, ds = g.fresh(), []
    for i in range(3):
        d, s = g.post(s, 'Grep', {'pattern': f'g{i}'}, sh(LIST))
    want('a note on a non-shell tool names no stop',
         d and d[1:], (note.replace('this Bash', 'this Grep'), None, 3, 0))
    uni = g.post(dict(g.fresh(), outs=[[g.out_hash(sh(LIST)), 'a' * 16, ''],
                                       [g.out_hash(sh(LIST)), 'b' * 16, '']]),
                 'Gr\xe9p', {'q': 1}, sh(LIST))[0]
    CHECKS[0] += 1
    if not (uni and uni[1].isascii() and 'Gr\\xe9p' in uni[1]):
        fail(f'a note with a non-ASCII tool name must be ASCII: {uni!r}')


def out_state_case(fail):
    """outs: an old state file without it loads with the other windows; a bad value
    restarts only that window."""
    def want(name, got, exp):
        CHECKS[0] += 1
        if got != exp:
            fail(f'{name}: want {exp} got {got}')

    h = g.call_hash(*A)
    old = dict(g.fresh(), calls=[h] * 3, denied={h: 1}, deny_run=2)
    del old['outs']
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, 'old.json')
        with open(p, 'w', encoding='ascii') as f:
            json.dump(old, f)
        s = g.load(p)
        want('a state file without outs loads with its windows', (s['calls'], s['deny_run'],
                                                                   s['outs']), ([h] * 3, 2, []))
        for bad in ('x', None, 5, [['a']], [['a', 5]], [[1, 2]], ['ab'], {'a': 'b'},
                    [['a', 'b', 'c', 'd']], [['a', 'b', 5]]):
            with open(p, 'w', encoding='ascii') as f:
                json.dump(dict(old, outs=bad), f)
            try:
                s = g.load(p)
                got = (s['calls'], s['deny_run'], s['outs'])
            except Exception as e:
                got = repr(e)
            want(f'outs {bad!r} restarts that window only', got, ([h] * 3, 2, []))
        long = [[f'{i:016x}:100', f'{i:016x}', 'sh'] for i in range(30)]
        with open(p, 'w', encoding='ascii') as f:
            json.dump(dict(old, outs=long), f)
        want('a long outs is cut to the window', g.load(p)['outs'], long[-g.OUT_WINDOW:])
        with open(p, 'w', encoding='ascii') as f:
            json.dump(dict(old, outs=[['a' * 16 + ':9', 'b' * 16]]), f)
        want('a two-field entry (the first build) loads as a non-shell call',
             g.load(p)['outs'], [['a' * 16 + ':9', 'b' * 16, '']])


def out_e2e(fail):
    """PostToolUse as Claude Code runs it: the note is additionalContext; the stop adds
    continue false and a stopReason; the state file holds no result text; a PostToolUse
    without tool_response, or any other event, gives nothing and changes nothing."""
    with tempfile.TemporaryDirectory() as t:
        env = dict(os.environ, TEMP=t, TMP=t, TMPDIR=t)
        sd = os.path.join(t, 'lis-loop-guard')

        def hook(sid, ev, item, resp=None, raw=None):
            p = {'session_id': sid, 'cwd': t, 'hook_event_name': ev, 'tool_name': item[0],
                 'tool_input': item[1]}
            if ev == 'PostToolUse' and resp is not None:
                p['tool_response'] = resp
            r = subprocess.run([sys.executable, '-I', HOOK],
                               input=raw if raw is not None else json.dumps(p).encode(),
                               capture_output=True, env=env, timeout=20)
            return r.returncode, r.stdout.decode('ascii', 'replace').strip(), r.stderr

        def state(sid):
            try:
                with open(os.path.join(sd, sid + '.json'), encoding='ascii') as f:
                    return f.read()
            except OSError:
                return None

        CHECKS[0] += 8
        outs = []
        for name, ti, resp in same_out(8):
            hook('o1', 'PreToolUse', (name, ti))
            outs.append(hook('o1', 'PostToolUse', (name, ti), resp))
        if [o[0] for o in outs] != [0] * 8 or [o[1] for o in outs[:2]] != ['', '']:
            fail(f'e2e out: the first 2 results give no output, all exit 0: {outs[:2]}')
        note = json.loads(outs[2][1]) if outs[2][1] else {}
        if not (set(note) == {'hookSpecificOutput'} and set(note['hookSpecificOutput']) == {
                'hookEventName', 'additionalContext'}
                and note['hookSpecificOutput']['hookEventName'] == 'PostToolUse'
                and 'result of 2 other different tool calls' in note['hookSpecificOutput'][
                    'additionalContext']):
            fail(f'e2e out: the note is additionalContext only: {outs[2][1]!r}')
        stop = json.loads(outs[7][1]) if outs[7][1] else {}
        if not (stop.get('continue') is False and isinstance(stop.get('stopReason'), str)
                and stop['stopReason'].isascii()
                and '8 different shell commands' in stop['stopReason']
                and stop.get('hookSpecificOutput', {}).get('hookEventName') == 'PostToolUse'
                and 'decision' not in stop):
            fail(f'e2e out: the stop output: {outs[7][1]!r}')
        text = state('o1') or ''
        if not text or 'node' in text or 'src/file' in text:
            fail(f'e2e out: the state file must hold hashes only: {text[:200]!r}')
        before = state('o1')
        item = bash('ls -la src | sort -k99')
        got = [hook('o1', 'PostToolUse', item), hook('o1', 'PostToolUseFailure', item, sh(LIST))]
        got.append(hook('o5', 'PostToolUse', item))
        if got != [(0, '', b'')] * 3 or state('o1') != before or state('o5') is not None:
            fail(f'e2e out: PostToolUse without tool_response, and PostToolUseFailure, give '
                 f'nothing and change nothing: {got}')
        for name, ti, resp in same_out(2, base='cat x'):
            hook('o2', 'PostToolUse', (name, ti), resp)
        hook('o2', 'UserPromptSubmit', A)
        got = hook('o2', 'PostToolUse', same_out(3, base='cat x')[2][:2], sh(LIST))
        if got != (0, '', b'') or len(json.loads(state('o2'))['outs']) != 1:
            fail(f'e2e out: a new user message clears the result window: {got} {state("o2")}')
        big = sh('z' * (g.MAX_INPUT + 10))
        got = hook('o3', 'PostToolUse', bash('cat big'), big)
        if got[:2] != (0, '') or state('o3') is not None:
            fail(f'e2e out: a result over MAX_INPUT gives nothing and keeps no state: {got[:2]}')
        for resp in ('plain text', 5, [], {'stdout': ['a', {'b': None}]}):
            got = hook('o4', 'PostToolUse', bash('x'), resp)
            if got != (0, '', b''):
                fail(f'e2e out: odd tool_response {resp!r} gives nothing: {got}')
                break
        if any(name.endswith(('.lock', '.tmp', '.stale')) for name in os.listdir(sd)):
            fail('e2e out: left a lock, tmp or stale file behind')


def main():
    fails = []
    core(fails.append)
    lock_cases(fails.append)
    permission_case(fails.append)
    e2e(fails.append)
    link_cases(fails.append)
    sid_cases(fails.append)
    old_state_case(fails.append)
    web_cases(fails.append)
    web_state_case(fails.append)
    stop_cases(fails.append)
    stop_state_case(fails.append)
    stop_e2e(fails.append)
    prompt_e2e(fails.append)
    out_cases(fails.append)
    out_state_case(fails.append)
    out_e2e(fails.append)
    budget_cases(fails.append)
    budget_stop_cases(fails.append)
    budget_state_case(fails.append)
    budget_e2e(fails.append)
    n = CHECKS[0] + 22  # rule, lock and e2e checks, plus the 22 mutation pins below
    # mutation pins: the budget stop cases must go red when BUDGET_STOP_AFTER is mutated
    for val in (7, 9):
        old = g.BUDGET_STOP_AFTER
        g.BUDGET_STOP_AFTER = val
        red = []
        try:
            budget_stop_cases(red.append)
        except Exception as e:
            red.append(repr(e))
        g.BUDGET_STOP_AFTER = old
        if not red:
            fails.append(f'mutation pin: BUDGET_STOP_AFTER {old}->{val} stayed green')
    # mutation pins: the budget cases must go red when WEB_BUDGET is mutated
    for val in (39, 41):
        old = g.WEB_BUDGET
        g.WEB_BUDGET = val
        red = []
        try:
            budget_cases(red.append)
        except Exception as e:
            red.append(repr(e))
        g.WEB_BUDGET = old
        if not red:
            fails.append(f'mutation pin: WEB_BUDGET {old}->{val} stayed green')
    # mutation pins: the output-repeat cases must go red when its constants are mutated
    for const, val in (('OUT_WARN_AT', 2), ('OUT_WARN_AT', 4), ('OUT_STOP_AT', 7),
                       ('OUT_STOP_AT', 9), ('OUT_WINDOW', 11), ('OUT_WINDOW', 13),
                       ('OUT_MIN_LEN', 63), ('OUT_MIN_LEN', 65)):
        old = getattr(g, const)
        setattr(g, const, val)
        red = []
        try:
            out_cases(red.append)
        except Exception as e:
            red.append(repr(e))
        setattr(g, const, old)
        if not red:
            fails.append(f'mutation pin: {const} {old}->{val} stayed green')
    # mutation pins: the stop cases must go red when STOP_AFTER is mutated
    for val in (3, 5):
        old = g.STOP_AFTER
        g.STOP_AFTER = val
        red = []
        try:
            stop_cases(red.append)
        except Exception as e:
            red.append(repr(e))
        g.STOP_AFTER = old
        if not red:
            fails.append(f'mutation pin: STOP_AFTER {old}->{val} stayed green')
    # mutation pins: the core cases must go red when the constants are mutated
    for const, val in (('THRESHOLD', 4), ('WINDOW', 100), ('THRESHOLD', 2), ('WINDOW', 11),
                       ('EDIT_STREAK_MAX', 9), ('EDIT_STREAK_MAX', 11)):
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
    # mutation pin: acquire returning True without taking the lock
    real, red = g.acquire, []
    g.acquire = lambda lock: True
    try:
        lock_cases(red.append)
    finally:
        g.acquire = real
    if not red:
        fails.append('mutation pin: acquire without a lock stayed green')
    # mutation pin: a mutation path that is never found disables the edit streak rule
    real, red = g.mut_path, []
    g.mut_path = lambda tool_input: None
    try:
        core(red.append)
    finally:
        g.mut_path = real
    if not red:
        fails.append('mutation pin: edit streak without a path stayed green')
    for f in fails:
        print('FAIL', f)
    print(f'{n - len(fails)}/{n} passed')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
