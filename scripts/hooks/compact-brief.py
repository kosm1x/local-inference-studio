"""compact-brief: PreCompact hook that asks the compaction summary to stay short and fixed in
form.

Measured 2026-12-07/08 (local 35B model, Claude Code 2.1.318, lis-web and host): compaction
summaries ran 5.8K-16.4K tokens (two hit the 16,384 output limit), and 10 compactions took
1,486 s, 34 % of generation time.

The hooks reference (code.claude.com/docs/en/hooks, "PreCompact output", read 2026-12-08):
"When a PreCompact hook exits 0 and doesn't block, Claude Code uses its stdout as
instructions for the compaction summary. Keep that stdout under 10,000 characters per
hook. Claude Code cuts longer output at the cap and appends a marker." The bundled source
of Claude Code 2.1.337 appends the trimmed stdout of each such hook to the summary prompt
under "Additional Instructions:", after any /compact argument, and sends none from inside a
subagent. UNVERIFIED for 2.1.318 (the lis-web image).

Stdin is one JSON object; when its hook_event_name is PreCompact, stdout is BRIEF as plain
text (no JSON: on PreCompact plain text is the hook's answer). Anything else (another event,
input that does not parse) prints nothing. Always exit 0, so it never blocks a compaction.
Stdlib only, run with `python -I`. ASCII only.
"""
import json
import sys

MAX_INPUT = 1_000_000  # stdin bytes read; more is malformed input
BRIEF = (
    'Summary length and form, set by the launcher of this session. These instructions '
    'override the default summary instructions above, including their requests for full code '
    'snippets, for every user message or for a chronological account. If the user gave '
    'instructions for this summary, follow those where they differ from these.\n'
    'Write the summary in at most 1,200 words. Keep any analysis block under 150 words. Use '
    'exactly these five sections, in this order, each a short list:\n'
    '1. Task and current step: the user\'s goal in one or two sentences, and the step in '
    'progress when the conversation was cut.\n'
    '2. Files changed: every file created or changed, by full path, with one line on what '
    'changed.\n'
    '3. Facts verified: each fact a tool output confirmed, with its file:line or the command '
    'that showed it, and any figure copied exactly.\n'
    '4. Decisions and user instructions: every instruction or correction the user gave, '
    'quoted verbatim, and each decision taken, with its reason in one line.\n'
    '5. Next step: the one next action, specific enough to start without reading again what '
    'this summary already states.\n'
    'Do not paste code, file contents, diffs or tool output: name the file and the line range '
    'instead, so it can be read again if needed. Do not retell the conversation in order; '
    'state where things stand. Leave out abandoned approaches unless their reason matters for '
    'the next step.\n'
)


def main():
    try:
        data = json.loads(sys.stdin.buffer.read(MAX_INPUT + 1))
    except ValueError:
        return
    if isinstance(data, dict) and data.get('hook_event_name') == 'PreCompact':
        sys.stdout.buffer.write(BRIEF.encode('ascii'))  # LF line ends on Windows too
        sys.stdout.flush()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
