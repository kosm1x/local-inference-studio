"""Tests for scripts/hooks/compact-brief.py. Run: python -I scripts/hooks/tests/compact-brief_test.py [hook]

Exit 0 = all pass. The optional argument is a hook file to test instead of the default.
The hook runs as Claude Code runs it (stdin JSON, python -I).
"""
import importlib.util
import json
import os
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, '..', 'compact-brief.py')
spec = importlib.util.spec_from_file_location('compact_brief', HOOK)
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

SECTIONS = ['1. Task and current step:', '2. Files changed:', '3. Facts verified:',
            '4. Decisions and user instructions:', '5. Next step:']


def hook(raw):
    r = subprocess.run([sys.executable, '-I', HOOK], input=raw, capture_output=True, timeout=20)
    return r.returncode, r.stdout.decode('ascii', 'replace'), r.stderr


def main():
    fails, n = [], 0

    def check(name, ok, detail=''):
        nonlocal n
        n += 1
        if not ok:
            fails.append(f'{name}: {detail}')

    b = g.BRIEF
    check('the brief is ASCII and under the 10,000-character PreCompact cap',
          b.isascii() and len(b) < 10_000, len(b))
    check('the brief asks for at most 1,200 words and a short analysis',
          'at most 1,200 words' in b and 'Keep any analysis block under 150 words' in b, b[:400])
    check('the five sections, in order', all(s in b for s in SECTIONS)
          and [b.index(s) for s in SECTIONS] == sorted(b.index(s) for s in SECTIONS), b)
    check('no pasted code or contents, no chronological retelling, user words verbatim',
          'Do not paste code, file contents, diffs or tool output' in b
          and 'Do not retell the conversation in order' in b and 'quoted verbatim' in b
          and 'file:line' in b, b)
    check('it overrides the default prompt\'s code snippets and message list, not the user',
          'override the default summary instructions above' in b and 'full code snippets' in b
          and 'If the user gave instructions for this summary, follow those where they differ'
          in b and 'any conflicting instruction' not in b, b)
    for trig, ci in (('auto', None), ('manual', None), ('manual', 'keep the test names')):
        rc, out, err = hook(json.dumps({'session_id': 's', 'hook_event_name': 'PreCompact',
                                        'trigger': trig, 'custom_instructions': ci}).encode())
        check(f'PreCompact {trig}: the brief as plain text, exit 0', (rc, out, err) == (0, b, b''),
              f'{rc} {out[:80]!r} {err!r}')
    for name, raw in (('SessionStart', json.dumps({'hook_event_name': 'SessionStart',
                                                   'source': 'compact'}).encode()),
                      ('PostCompact', json.dumps({'hook_event_name': 'PostCompact'}).encode()),
                      ('no event name', b'{"trigger": "auto"}'), ('not JSON', b'{oops'),
                      ('a list', b'[]'), ('empty', b''), ('not UTF-8', b'\xff\xfe\x00'),
                      ('over MAX_INPUT', b'{"hook_event_name": "PreCompact", "x": "'
                       + b'y' * g.MAX_INPUT + b'"}')):
        rc, out, err = hook(raw)
        check(f'{name}: no output, exit 0', (rc, out) == (0, ''), f'{rc} {out[:80]!r}')
    for f in fails:
        print('FAIL', f)
    print(f'{n - len(fails)}/{n} passed')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
