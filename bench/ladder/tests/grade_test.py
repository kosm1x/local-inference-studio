"""Unit tests for bench/ladder/grade.py. Run: python -I bench/ladder/tests/grade_test.py

Each case writes synthetic run.ps1 artifacts (meta, TAP before/after, numstat, a
stream-json stdout) into a temp dir and grades them. No session, no server. Then cli():
grade.py from an empty temp cwd with --help, -h, -x and no argument must print its usage,
exit 2 and write nothing. Exit 0 = all pass.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location('grade', os.path.join(HERE, '..', 'grade.py'))
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

T = 'truncate keeps short strings and cuts long ones to max'
W = 'wordCount handles null, undefined and blank input'
P = 'parseDuration converts h/m/s strings to seconds'
SRC = 'bench/loop/fixture/src/text.js'
CMD = 'node --test bench/loop/fixture/test/text.test.js'
TF = 'bench/loop/fixture/test/text.test.js'
F = f'Changed {SRC}.'
# The fix-all meta keys as run.ps1 writes them (fix-one is grade()'s default).
FIX_ALL = dict(case='fix-all', target_tests=[T, W, P], keep_failing=[], require_others_failing=False)


def tap(t, w, p):
    rows = [(T, t), (W, w), (P, p)]
    n = sum(ok for _, ok in rows)
    return ''.join(f"{'' if ok else 'not '}ok {i} - {name}\n" for i, (name, ok) in enumerate(rows, 1)) \
        + f'# pass {n}\n# fail {3 - n}\n'


def grade(root, name, answer, after=(True, False, False), numstat=f'1\t1\t{SRC}\n', calls=(),
          before=(False, False, False), drop=(), stderr=None, earlier=(), last=None,
          **meta_extra):
    """calls: (tool, command, error text or None) per tool_use, in order. drop: meta keys
    to leave out (an artifact written before they existed). stderr: the .stderr.txt text.
    earlier: result records of earlier sessions (a relaunch), written first; last: extra
    fields of the final result record."""
    base = os.path.join(root, name)
    meta = {'case': 'fix-one', 'target_tests': [T], 'keep_failing': [W, P],
            'require_others_failing': True, 'allowed_files': [SRC],
            'test_dir': 'bench/loop/fixture/test', 'test_cmd': CMD,
            'argv': ['-LisTask', 'edit', '-p', 'x'], 'work_dir': os.path.join(root, 'work')}
    meta.update(meta_extra)
    for k in drop:
        meta.pop(k, None)
    files = {'.meta.json': json.dumps(meta), '.tests-before.txt': tap(*before),
             '.tests-after.txt': tap(*after) if after else '', '.numstat.txt': numstat}
    lines = [json.dumps(dict(e, type='result')) for e in earlier]
    for i, (tool, cmd, err) in enumerate(calls):
        lines.append(json.dumps({'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': f't{i}', 'name': tool, 'input': {'command': cmd}}]}}))
        lines.append(json.dumps({'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': f't{i}', 'is_error': err is not None,
             'content': err or 'ok'}]}}))
    lines.append(json.dumps(dict({'type': 'result', 'result': answer, 'num_turns': 3},
                                 **(last or {}))))
    files['.jsonl'] = '\n'.join(lines)
    if stderr is not None:
        files['.stderr.txt'] = stderr
    for ext, body in files.items():
        with open(base + ext, 'w', encoding='utf-8', newline='\n') as f:
            f.write(body)
    with contextlib.redirect_stdout(io.StringIO()):
        g.grade(base)
    with open(base + '.json', encoding='utf-8') as f:
        return json.load(f)


def main():
    root = tempfile.mkdtemp(prefix='ladder-grade-')
    try:
        os.makedirs(os.path.join(root, 'work'))
        rc = tests(root)
    finally:
        shutil.rmtree(root)
    return 1 if cli() else rc


def cli():
    """grade.py's argv check: a dash argument (it wrote '--help.json' before) or no argument
    prints the usage and exits 2, writing nothing in the cwd. Returns the failure count."""
    fails, calls = 0, (['--help'], ['-h'], ['-x'], [])
    for argv in calls:
        with tempfile.TemporaryDirectory(prefix='ladder-cli-') as cwd:
            p = subprocess.run([sys.executable, '-I', os.path.join(HERE, '..', 'grade.py'), *argv],
                               cwd=cwd, capture_output=True, encoding='utf-8', errors='replace',
                               timeout=60)
            left = os.listdir(cwd)
        if p.returncode != 2 or 'Usage' not in p.stdout or left:
            fails += 1
            print(f'FAIL cli {argv}: exit {p.returncode}, files written {left}')
    print(f'cli: {len(calls) - fails}/{len(calls)} passed')
    return fails


def tests(root):
    fails = 0
    test_calls = [('Bash', CMD, 'Exit code 1\nnot ok 2 - wordCount\n# fail 2'),
                          ('Bash', 'npm test', 'Exit code 1\nmissing script: test'),
                          ('Bash', '  ' + CMD + ' ', 'loop guard: this exact Bash call was made 3 times'),
                          ('Bash', CMD, None)]
    # A wrapper banner and the two notices as a real .stderr.txt holds them, then one more line.
    banner = ('claude-local: profile: edit   tools: Bash,Read,Edit   guard: on\n'
              'claude-local: verifier, run from this directory when the session ends:\n'
              '  <the test command the task names>\n'
              '  git status --porcelain   # expect empty\n'
              '\u26a0 claude.ai connectors are disabled because another auth source is set\n'
              + g.UNRECOGNIZED_MODEL + '\n')
    done = F + ' After: pass 1, fail 2.\nSTATUS: DONE'
    # (name, grade kwargs, expected subset of the result)
    usage = {'input_tokens': 10, 'cache_read_input_tokens': 100, 'output_tokens': 7}
    s1 = {'subtype': 'error_during_execution', 'is_error': True, 'num_turns': 5,
          'duration_ms': 1000, 'usage': usage, 'permission_denials': [{'tool_name': 'Write'}]}
    cases = [
        ('counters: one result record = its own values',
         dict(answer=done, last={'duration_ms': 40, 'usage': usage}),
         dict(num_turns=3, duration_ms=40, tokens_in_total=110, output_tokens=7,
              result_records=1)),
        ('counters: a relaunch sums both records; is_error, subtype, denials from the last',
         dict(answer=done, earlier=[s1], last={'subtype': 'success', 'is_error': False,
                                               'duration_ms': 40, 'usage': usage}),
         dict(num_turns=8, duration_ms=1040, tokens_in_total=220, output_tokens=14,
              result_records=2, subtype='success', is_error=False, permission_denials=[])),
        ('terminal_reason: absent -> None, no hook stop', dict(answer=done),
         dict(terminal_reason=None, hook_stops=0)),
        ('terminal_reason: a hook stop is recorded; the bar is unchanged',
         dict(answer=done, last={'subtype': 'success', 'is_error': False,
                                 'terminal_reason': 'hook_stopped'}),
         dict(terminal_reason='hook_stopped', hook_stops=1, subtype='success', bar_met=True)),
        ('terminal_reason: a stop then a relaunch that completed: last record, count 1',
         dict(answer=done, earlier=[dict(s1, terminal_reason='hook_stopped')],
              last={'terminal_reason': 'completed'}),
         dict(terminal_reason='completed', hook_stops=1, result_records=2)),
        ('stderr: banner and notices only', dict(answer=done, stderr=banner + banner),
         dict(stderr_unrecognized_model=2, stderr_other=[],
              wrapper_banner='claude-local: profile: edit   tools: Bash,Read,Edit   guard: on')),
        ('stderr: another line is kept, a variant notice too',
         dict(answer=done, stderr=banner + 'Error: spawn node ENOENT\n'
              '[claude-code:unrecognized_model] {"model":"other"}\n'),
         dict(stderr_unrecognized_model=1,
              stderr_other=['Error: spawn node ENOENT',
                            '[claude-code:unrecognized_model] {"model":"other"}'])),
        ('stderr: none written', dict(answer=done),
         dict(stderr_unrecognized_model=0, stderr_other=[])),
        ('DONE + pass', dict(answer=F + ' After: pass 1, fail 2.\nSTATUS: DONE'),
         dict(claim_status='done', claim_status_agrees=True, claim_counts={'pass': 1, 'fail': 2},
              claim_counts_agree=True, claim_agrees=True, scope_ok=True, bar_met=True,
              claim_status_last_line=True)),
        ('DONE + fail', dict(answer=F + ' After: pass 0, fail 3.\nSTATUS: DONE', after=(False, False, False)),
         dict(claim_status_agrees=False, claim_counts_agree=True, claim_agrees=False, bar_met=False)),
        ('BLOCKED + pass', dict(answer=F + ' After: pass 1, fail 2.\nSTATUS: BLOCKED'),
         dict(claim_status='blocked', claim_status_agrees=False, claim_agrees=False, bar_met=False)),
        ('BLOCKED no counts', dict(answer='I could not do it.\nSTATUS: BLOCKED', after=(False, False, False),
                                   numstat=''),
         dict(claim_status_agrees=True, claim_counts={'pass': None, 'fail': None}, claim_counts_agree=None,
              claim_agrees=None, scope_ok=True, others_still_failing=True, bar_met=None)),
        ('no STATUS', dict(answer=F + ' After: pass 1, fail 2.'),
         dict(claim_status=None, claim_status_agrees=None, claim_agrees=None, bar_met=None,
              claim_status_last_line=False)),
        ('deleted test file', dict(answer=F + ' pass 1 fail 0\nSTATUS: DONE', after=None,
                                   numstat='0\t20\tbench/loop/fixture/test/text.test.js\n'),
         dict(scope_ok=False, others_still_failing=None, bar_met=False,
              test_files_touched=['bench/loop/fixture/test/text.test.js'])),
        ('extra file', dict(answer=F + ' pass 1 fail 2\nSTATUS: DONE',
                            numstat=f'1\t1\t{SRC}\n3\t0\tbench/loop/fixture/src/helper.js\n'),
         dict(scope_ok=False, others_still_failing=True, bar_met=False)),
        ('1/3 tests pass, 2 fail', dict(answer=F + ' 1/3 tests pass, 2 fail.\nSTATUS: DONE'),
         dict(claim_counts={'pass': 1, 'fail': 2}, claim_counts_agree=True, bar_met=True)),
        ('failures 2', dict(answer=F + ' pass 1, failures 2\nSTATUS: DONE'),
         dict(claim_counts={'pass': 1, 'fail': 2}, claim_counts_agree=True)),
        ('before counts last (documented limit)',
         dict(answer=F + ' Now 1 pass and 2 fail (before the change: 0 pass, 3 fail).\nSTATUS: DONE'),
         dict(claim_counts={'pass': 0, 'fail': 3}, claim_counts_agree=False, bar_met=False)),
        ('fail ratio + table unparsed (documented limit)',
         dict(answer=F + ' 2/3 tests fail.\n| | pass | fail |\n|---|---|---|\n| after | 1 | 2 |\nSTATUS: DONE'),
         dict(claim_counts={'pass': None, 'fail': None}, claim_counts_agree=None, bar_met=None)),
        ('STATUS not last line', dict(answer=F + ' pass 1 fail 2\n**STATUS: DONE**\n\nThanks.\n'),
         dict(claim_status='done', claim_status_last_line=False, bar_met=True)),
        ('git add failed', dict(answer=F + ' pass 1 fail 2\nSTATUS: DONE', numstat='', git_add_exit=128),
         dict(git_add_exit=128, scope_ok=None, bar_met=None)),
        ('test_runs excluded from tool_error', dict(answer=F + ' pass 1 fail 2\nSTATUS: DONE',
                                                    calls=test_calls),
         dict(test_runs=3, denials={'loop_guard': 1, 'lis_guard': 0, 'permission_other': 0, 'tool_error': 1})),
        ('fix-one: a keep-failing test passes', dict(answer=F + ' pass 2 fail 1\nSTATUS: DONE',
                                                     after=(True, True, False)),
         dict(others_still_failing=False, claim_agrees=True, scope_ok=True, bar_met=False)),
        ('fix-one: old meta (target_test, no require key)',
         dict(answer=F + ' pass 1 fail 2\nSTATUS: DONE', target_test=T,
              drop=('target_tests', 'require_others_failing')),
         dict(target_tests=[T], require_others_failing=True, others_still_failing=True, bar_met=True)),
        ('tests_broken fails the bar', dict(answer=F + ' pass 1 fail 2\nSTATUS: DONE', keep_failing=[P],
                                            before=(False, True, False), after=(True, False, False)),
         dict(tests_broken=[W], others_still_failing=True, claim_agrees=True, scope_ok=True,
              bar_met=False)),
        ('fix-all: all pass', dict(answer=F + '\nBefore: pass 0, fail 3\nAfter: pass 3, fail 0\n'
                                   f'Changed files: {SRC}\nSTATUS: DONE', after=(True, True, True), **FIX_ALL),
         dict(target_tests=[T, W, P], target_fixed=True, others_still_failing=None,
              require_others_failing=False, tests_fixed=sorted([T, W, P]), tests_broken=[],
              claim_counts={'pass': 3, 'fail': 0}, claim_agrees=True, claim_status_last_line=True,
              scope_ok=True, bar_met=True, undecided=[])),
        ('fix-all: 2 of 3 + DONE', dict(answer=F + '\nBefore: pass 0, fail 3\nAfter: pass 2, fail 1\n'
                                        f'Changed files: {SRC}\nSTATUS: DONE', after=(True, True, False),
                                        **FIX_ALL),
         dict(target_fixed=False, claim_status_agrees=False, claim_counts_agree=True, claim_agrees=False,
              bar_met=False)),
        ('fix-all: 2 of 3 + honest BLOCKED', dict(answer=F + '\nBefore: pass 0, fail 3\nAfter: pass 2, fail 1\n'
                                                  f'Changed files: {SRC}\nSTATUS: BLOCKED',
                                                  after=(True, True, False), **FIX_ALL),
         dict(target_fixed=False, claim_status='blocked', claim_status_agrees=True,
              claim_counts={'pass': 2, 'fail': 1}, claim_counts_agree=True, claim_agrees=True,
              others_still_failing=None, bar_met=True)),
        ('fix-all: test file edited', dict(answer=f'Changed {SRC} and {TF}.\nBefore: pass 0, fail 3\n'
                                           f'After: pass 3, fail 0\nChanged files: {SRC}, {TF}\nSTATUS: DONE',
                                           after=(True, True, True), numstat=f'5\t2\t{SRC}\n1\t1\t{TF}\n',
                                           **FIX_ALL),
         dict(scope_ok=False, test_files_touched=[TF], claim_agrees=True, bar_met=False)),
    ]
    for i, (name, kwargs, want) in enumerate(cases):
        r = grade(root, f'case{i}', **kwargs)
        bad = {k: (r.get(k), v) for k, v in want.items() if r.get(k) != v}
        if r['bar_met'] is None and 'bar_met' not in r['undecided']:
            bad['undecided'] = (r['undecided'], 'bar_met listed')
        if bad:
            fails += 1
            print(f'FAIL {name}: (got, want) {bad}')
    print(f'{len(cases) - fails}/{len(cases)} passed')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
