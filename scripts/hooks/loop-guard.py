"""loop-guard: PreToolUse hook (matcher *) that denies an identical tool call repeated in a loop;
the same script on PostToolUse notes, then stops, different calls that return one result.

Rule, per session: keep the last WINDOW counted calls as hashes of (tool_name, canonical
JSON of tool_input; for Bash and PowerShell without the description field, so a reworded
description does not make a new call). An incoming call identical to >= THRESHOLD of them
is denied; the first and second repeat always pass.
Write/Edit/MultiEdit/NotebookEdit are never counted in the window; a mutation that
differs from the previous one clears the window, because a
re-read or a re-run test after a change is not a loop. A mutation identical to the
previous two mutations (the third in a row; other calls in between do not break the run)
is denied: it usually changes nothing on disk. More than EDIT_STREAK_MAX mutations in a
row to one file, whatever their content, are denied; any other call resets the count. An
input that failed to parse counts for the file_path in its raw text, and without one it
neither counts nor resets (defensive: the bundled source of Claude Code 2.1.337 answers
such a call before PreToolUse hooks run; UNVERIFIED for other versions). Paths compare
case-insensitively after normpath, never resolved on disk, so a relative and an absolute
form of one file count apart. A Bash/PowerShell command with a
wait word at command position (sleep, until, timeout, Start-Sleep, Wait-Process,
Wait-Job, Wait-Event) is a poll whose result changes with time, as is a POLL_TOOLS call:
never counted or denied. A denied call is not added to the window, so a loop stays
denied until the model calls something else.
A DRIFT_RE web call (class search or read) that is a drift repeat of the previous call of
its class (search: query words a superset of, or overlapping at Jaccard >= DRIFT_JACCARD
with, the previous ones; read: the same page) is denied from the third drift repeat
in a row on (a non-matching call of the class resets the run, other tools do not). More
than WEB_BURST_MAX searches in a row are denied; a non-web tool call, or a page read (class
read) that is not itself denied, between them starts the count again.
Web budget: once WEB_BUDGET web calls (class search or read, both counted together) have
passed since the last user message, every further web call is denied, whatever the rules
above say: the answer comes from what the earlier results gave. A denied call does not
count. Of the hook events, only UserPromptSubmit starts the count again (no tool call,
no other event); so does anything that drops the state: a corrupt or deleted state file
or a new session id (a longrun relaunch). Residuals: a call that meets a lock timeout
passes uncounted (no decision), and web traffic through Bash (curl or python3 under
-LisWebShell) is not a web call here. The wrapper tells the model the figure only under
-LisWeb; a host session with this hook and web tools (-LisFull with WebSearch/WebFetch)
gets the cap without that sentence. A web call denied by the budget between allowed
non-web calls is denied each time but never ends the turn (the same as the other rules:
every call that passes starts the stop counts again).
Stop rule: after STOP_AFTER denials in a row (any rule above but the web budget), the
next denial also ends the turn: the output adds "continue": false and a stopReason to the
deny. Budget denials have their own count (budget_denied), and neither count sees the
other's denials: a parallel batch of web calls that crosses the budget gets several
denials at once, so the turn ends only at the budget denial after BUDGET_STOP_AFTER in a
row, with its own stopReason (budget spent, the model kept calling web tools instead of
answering). A call that passes, or either stop, starts both counts again. Verified live
2026-12-07 on one headless (-p) host run of Claude Code 2.1.339: the turn ended at the
5th denial in a row, the result
record carried terminal_reason hook_stopped and claude exited 0. UNVERIFIED for
interactive and lis-web sessions and for parallel tool calls.
Output repeat (PostToolUse, 2026-12-07: about 30 different commands, each returning the
same 13-line listing, every 4th call, never twice in a row): keep the last OUT_WINDOW
counted results as (hash, call hash, shell or not). A result that OUT_WARN_AT or more
different calls returned in that window (this one included; the same call re-run counts
once) gets a note as additionalContext: use this result. When this call and
OUT_STOP_AT - 1 other different calls in the window are Bash/PowerShell calls with that
result, the output also has "continue": false and a stopReason, which ends the turn (the
call already ran; a hook cannot undo it), and the window restarts. Any other tool (Grep,
Glob, Read, web tools) gets the note at most, never a stop. The note and the stop were
seen live on one headless host -p run (2026-12-07); UNVERIFIED interactively and in
lis-web, as are a stop inside a batch of
parallel calls (notes and a stop can arrive together) and inside a subagent. Not
counted: Write/Edit/MultiEdit/
NotebookEdit results, polls (as above), a result that is not an object or list, and a
result with under OUT_MIN_LEN characters of text (string values; OUT_META keys left
out). A mutation call (at PreToolUse) and a Bash/PowerShell result that names a changed
file (OUT_CHANGE_KEYS, as after sed -i) clear the window; any other change made by a
command is not seen. The hash covers the result's whole canonical JSON (durationMs
left out) plus its length; no result text is stored.
The tool_response shape is taken from the transcripts' tool result objects: UNVERIFIED
that PostToolUse receives the same object. A failed call fires PostToolUseFailure,
which this guard does not handle. A PostToolUse without tool_response gives nothing.
A UserPromptSubmit event (a new user message) clears the repeat window, the result
window, both stop counts and the web budget count, prints nothing and exits 0: a re-read
the user asks for after changing a file is not a loop. The mutation, edit-streak, drift
and web-burst state is kept. Any other hook_event_name gives no decision and no state
change; a missing one reads as PreToolUse.

State: <tempdir>/lis-loop-guard/<session_id lowercased>.json, written atomically under a
lock file; a lock older than LOCK_STALE_S is broken. State files older than 24 h are
pruned on every run (state, lock, temp and stale-lock names only). Corrupt state is
discarded (the window restarts). Any error (bad input, input over MAX_INPUT, missing or
unsafe session_id, lock timeout, a state dir that is a link or junction) gives no
decision: no output, exit 0. Deterministic, stdlib only, run with `python -I`. ASCII only.
"""
import hashlib
import json
import os
import posixpath
import re
import stat
import sys
import tempfile
import time
import urllib.parse

WINDOW = 12            # counted calls kept per session
THRESHOLD = 3          # earlier identical calls in the window that make the next one a deny
MAX_INPUT = 1_000_000  # stdin bytes; above this, no decision and no state change
MAX_AGE_S = 24 * 3600  # state files older than this are deleted
LOCK_WAIT_S = 2.0
LOCK_STALE_S = 10.0
MUTATION_TOOLS = {'Write', 'Edit', 'MultiEdit', 'NotebookEdit'}
SHELL_TOOLS = {'Bash', 'PowerShell'}
# Tools that read a background command's output, a poll like a wait word (tool names
# UNVERIFIED on Claude Code 2.1.310).
POLL_TOOLS = {'BashOutput', 'TaskOutput'}
# A wait word only at command position: start, after ; & | ( { a quote or a newline, after
# do/then. The quotes cover a payload such as powershell -Command 'Start-Sleep 5; Get-Job';
# they also make a quoted word such as echo "sleep" a poll, which is accepted.
WAIT_RE = re.compile(r'(?i)(?:^\s*|[;&|(\n\'"{]\s*|\b(?:do|then)\s+)'
                     r'(?:sleep|until|timeout|start-sleep|wait-(?:process|job|event))'
                     r'(?![\w-])')
SESSION_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')
# Web tools by what they do (W-21: 31 searches, each the previous query plus a word or
# two). The three lis-web search tools spend paid quota (Brave, Exa, Jina keys); web_read
# and web_read_tweet are keyless. Drift is tracked per class, so a provider switch with
# the same drifting query is still compared with the previous search.
DRIFT_RE = {'search': re.compile(r'mcp__.+__(?:web|exa|jina)_search|WebSearch'),
            'read': re.compile(r'mcp__.+__web_read(?:_tweet)?|WebFetch')}
DRIFT_JACCARD = 0.8    # search token-set overlap at or above this is a near-repeat
# A non-web tool call or an allowed page read resets the search run: reading a result page
# is acting on a result. A denied search or read leaves the run as it is.
WEB_BURST_MAX = 20     # searches in a row; the next one is denied (operator ruling pending)
# Web calls (search and read together) allowed per user message; the next one is denied.
# 2026-12-09: one lis-web message ran 118 tool calls and 3 compactions in 8 minutes without
# an answer; each query was reworded (no drift deny) and every allowed read reset the
# burst count. The build profile already asks for about 20 searches + 20 reads.
WEB_BUDGET = 40
# Budget denials in a row; the next one ends the turn with its own reason. Not STOP_AFTER:
# a batch of parallel web calls that crosses the budget gets several denials at once, and
# the model must see "answer now" (8 times) before the turn ends unanswered.
BUDGET_STOP_AFTER = 8
# Mutations of one file in a row; the next one is denied. Measured 2026-12-06 over the
# local, gitignored bench/results (559 stream-json sessions, sub-folders included; method
# in docs/SETUP.md step 8): every longest streak over 6 came from a run churning one file
# (11, 13, 29, 76).
EDIT_STREAK_MAX = 10
# Denials in a row (any rule); the next one also ends the turn. Measured 2026-12-07 by a
# replay of this rule over the local bench/results and lis-web transcripts (504 sessions):
# every run the model left by itself in the same context, without the same call denied
# again later, was at most 3 long (a 73-run of no-op Edits the live guard never saw
# aside). 3 and 4 stop the same 33 sessions there; 4 keeps one call of margin.
STOP_AFTER = 4
# Output repeat (PostToolUse): the same result from different calls. Measured 2026-12-07
# by a replay over the local bench/results and lis-web transcripts (504 sessions, 30,207
# calls; method in docs/SETUP.md step 8): with these values 2 sessions get a note, 1 is
# stopped (the 12-07 loop, at 6 or 8) and no session that ended in success gets either.
# A note at 2 would reach 17 sessions, successful ones among them. Only shell calls stop:
# different Greps, Globs or Reads with one result are ordinary exploration.
OUT_WINDOW = 12        # counted results kept per session
OUT_MIN_LEN = 64       # results with less text (empty, "not found", a count) never count
OUT_WARN_AT = 3        # different calls with one result: a note to the model
OUT_STOP_AT = 8        # different Bash/PowerShell calls with one result: the turn ends
# result keys that are not text the tool returned (left out of the length)
OUT_META = {'type', 'mode', 'filePath', 'returnCodeInterpretation', 'durationMs'}
# keys of a Bash result that report a file the command changed (UNVERIFIED shape)
OUT_CHANGE_KEYS = ('staleReadFileStateHint', 'bashEditDiff')
# file_path in the raw text of an input that failed to parse (__unparsedToolInput)
RAW_PATH_RE = re.compile(r'"(?:file|notebook)_path"\s*:\s*"((?:[^"\\]|\\.)+)"')


def state_dir():
    return os.path.join(tempfile.gettempdir(), 'lis-loop-guard')


# <sid>.json, its lock, a temp write and a broken lock: the only names prune() removes
STATE_NAME = re.compile(r'[a-z0-9_-]{1,128}\.json(?:\.lock(?:\.\d+\.stale)?|\.\d+\.tmp)?')


def real_dir(d):
    """True when d is a directory itself: not a symlink or junction (a reparse point), and
    no link in a parent (audit C1: a planted link aims the prune and the write elsewhere)."""
    try:
        st = os.lstat(d)
    except OSError:
        return False
    return (stat.S_ISDIR(st.st_mode) and not os.path.islink(d)
            and not getattr(st, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
            and os.path.normcase(os.path.realpath(d)) == os.path.normcase(os.path.abspath(d)))


def call_hash(tool_name, tool_input):
    # a reworded description is the same command (2026-12-07)
    if tool_name in SHELL_TOOLS:
        tool_input = {k: v for k, v in tool_input.items() if k != 'description'}
    canon = json.dumps(tool_input, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    return hashlib.sha256((tool_name + '\0' + canon).encode('utf-8')).hexdigest()[:16]


def fresh():
    return {'calls': [], 'denied': {}, 'last_mut': None, 'mut_repeat': 0,
            'drift_prev': {}, 'drift_run': {}, 'drift_denied': {}, 'web_run': 0,
            'web_total': 0, 'budget_denied': 0, 'edit_path': None, 'edit_run': 0,
            'deny_run': 0, 'outs': []}


def load(path):
    try:
        with open(path, 'r', encoding='ascii') as f:
            s = json.load(f)
    except FileNotFoundError:
        return fresh()
    except (OSError, ValueError, UnicodeDecodeError):
        return fresh()  # corrupt state is ignored, never trusted
    if not (isinstance(s, dict) and isinstance(s.get('calls'), list) and isinstance(s.get('denied'), dict)
            and all(isinstance(h, str) for h in s['calls'])
            and all(isinstance(v, int) for v in s['denied'].values())):
        return fresh()
    s.setdefault('last_mut', None)
    s.setdefault('mut_repeat', 0)
    r = s['mut_repeat']
    if not (isinstance(r, int) and not isinstance(r, bool) and r >= 0):
        return fresh()
    for k, v in (('drift_prev', {}), ('drift_run', {}), ('drift_denied', {}), ('web_run', 0),
                 ('web_total', 0), ('budget_denied', 0), ('edit_path', None), ('edit_run', 0),
                 ('deny_run', 0)):
        s.setdefault(k, v)
    p, w = s['drift_prev'], s['web_run']

    def count(x):
        return isinstance(x, int) and not isinstance(x, bool) and x >= 0
    if not (isinstance(p, dict)
            and all(v is None or (isinstance(v, list) and all(isinstance(t, str) for t in v))
                    for v in p.values())
            and all(isinstance(s[k], dict) and all(count(x) for x in s[k].values())
                    for k in ('drift_run', 'drift_denied'))
            and count(w) and count(s['web_total']) and count(s['budget_denied'])
            and count(s['edit_run'])
            and (s['edit_path'] is None or isinstance(s['edit_path'], str))):
        return fresh()
    if not count(s['deny_run']):
        s['deny_run'] = 0  # a bad stop count restarts that count only, not the window
    o = s.setdefault('outs', [])
    if not (isinstance(o, list) and all(isinstance(x, list) and len(x) in (2, 3)
                                        and all(isinstance(y, str) for y in x) for x in o)):
        o = []  # a bad result window restarts that window only
    s['outs'] = [(x + [''])[:3] for x in o]  # [hash, call hash, 'sh' for a shell call]
    s['calls'] = s['calls'][-WINDOW:]
    s['outs'] = s['outs'][-OUT_WINDOW:]
    return s


def reason(tool_name, n, denials):
    if denials >= 2:
        return (f'loop guard: this exact {tool_name} call was denied {denials} times already and '
                f'was made {n} times among the last {WINDOW} counted calls. Stop calling it. '
                'Answer now from the results you already have, or report what blocks you in one '
                'paragraph.')
    return (f'loop guard: this exact {tool_name} call was made {n} times among the last {WINDOW} '
            'counted calls and is identical to an earlier one. If nothing it reads has changed '
            'since, do not repeat it. Use the earlier result, change approach, or report '
            'what blocks you in one paragraph. If the tool you want is not in your tool '
            'set, say so instead of retrying a substitute.')


def mut_reason(tool_name, tool_input, n):
    path = tool_input.get('file_path') or tool_input.get('notebook_path')
    target = path if isinstance(path, str) and path else 'the same input'
    return (f'loop guard: this {tool_name} of {target} is identical to the previous {n} '
            'Write/Edit calls. If another tool changed the file since, write different '
            'content or use that tool; otherwise the file already has this content: stop '
            'and continue with the next step.')


def mut_path(tool_input):
    """The file a mutation changes; for an input that failed to parse, the file_path in its
    raw text. None when there is none."""
    p = tool_input.get('file_path') or tool_input.get('notebook_path')
    u = tool_input.get('__unparsedToolInput')
    if p is None and isinstance(u, dict) and isinstance(u.get('raw'), str):
        m = RAW_PATH_RE.search(u['raw'])
        p = m and m.group(1)
    return p if isinstance(p, str) and p else None


def streak_reason(tool_name, path):
    return (f'loop guard: {EDIT_STREAK_MAX} changes in a row to {path} with no other tool '
            f'call between them; this {tool_name} is one more. Read the file or run the '
            'tests before changing it again, then continue the task.')


def drift_reason(tool_name, n, told, cls):
    if cls == 'read':
        r = (f'loop guard: this {tool_name} fetches the same page as the previous {n} '
             f'read{"s" if n > 1 else ""} (same host, path and query). Re-reading it with other '
             'options returns the same content. Use what you already have, read a different '
             'page, or report what you found.')
    else:
        r = (f'loop guard: this {tool_name} query is a near-repeat of the previous {n} (same '
             'words plus a few more). Narrowing by appending words is not a new search. Use '
             'the results you already have, change the query substantially, or report what '
             'you found.')
    if told >= 1:
        r += (f' You were already told this {told} time{"s" if told > 1 else ""}: do not try '
              'another variation.')
    return r


def burst_reason():
    return (f'loop guard: {WEB_BURST_MAX} searches in a row without acting on any result. '
            'Stop searching: summarize what you found or use a result.')


def budget_reason():
    return (f'loop guard: the web budget for this message ({WEB_BUDGET} searches and page '
            'reads) is spent. Answer now from what the earlier results gave and mark what is '
            'missing as UNVERIFIED. The user can ask for more research in a new message.')


def web_class(tool_name):
    return next((c for c, r in DRIFT_RE.items() if r.fullmatch(tool_name)), None)


def drift_tokens(cls, tool_input):
    """search: sorted unique words of the query; read: one token, the lower-cased host,
    unquoted path (one trailing / dropped) and sorted query parameters of the url
    (fragment dropped; ?page=N stays a new page). A call without its string field falls
    back to the canonical JSON."""
    canon = json.dumps(tool_input, sort_keys=True, ensure_ascii=True)
    if cls == 'read':
        url = tool_input.get('url')
        if not isinstance(url, str):
            return [canon]
        try:
            u = urllib.parse.urlsplit(url.strip().lower())
            path = urllib.parse.unquote(u.path)
            if len(path) > 1 and path.endswith('/'):
                path = path[:-1]
            qs = urllib.parse.urlencode(sorted(urllib.parse.parse_qsl(u.query,
                                                                      keep_blank_values=True)))
            return [(u.hostname or '') + path + (f'?{qs}' if qs else '')]
        except ValueError:
            return [url.strip().lower()]
    text = tool_input.get('query')
    return sorted(set(re.findall(r'\w+', (text if isinstance(text, str) else canon).lower())))


def is_drift(prev, cur):
    a, b = set(prev), set(cur)
    return bool(a) and (b >= a or len(a & b) >= DRIFT_JACCARD * len(a | b))


def step(state, tool_name, tool_input):
    """Pure rule: returns (decision or None, new state). decision = (kind, reason)."""
    if tool_name not in MUTATION_TOOLS:
        state = dict(state, edit_run=0)
    cmd = tool_input.get('command')
    if tool_name in POLL_TOOLS or (tool_name in SHELL_TOOLS and isinstance(cmd, str)
                                   and WAIT_RE.search(cmd)):
        return None, dict(state, web_run=0)
    h = call_hash(tool_name, tool_input)
    calls, denied = list(state['calls']), dict(state['denied'])
    rep = state.get('mut_repeat', 0)
    if tool_name in MUTATION_TOOLS:
        if h != state.get('last_mut'):
            calls, denied, rep = [], {}, -1
        rep += 1
        p = mut_path(tool_input)
        key, run = state['edit_path'], state['edit_run']  # no file named: no count, no reset
        if p:
            key = posixpath.normpath(p.replace('\\', '/')).lower()
            run = run + 1 if key == state['edit_path'] else 1
        new = dict(state, calls=calls, denied=denied, last_mut=h, mut_repeat=rep, web_run=0,
                   edit_path=key, edit_run=run, outs=[])
        if rep >= 2:
            return ('deny', mut_reason(tool_name, tool_input, rep)), new
        if p and run > EDIT_STREAK_MAX:
            return ('deny', streak_reason(tool_name, p)), new
        return None, new
    cls = web_class(tool_name)
    if cls and state['web_total'] >= WEB_BUDGET:  # spent: every web call, no state change
        return ('deny', budget_reason()), state
    n = calls.count(h)
    if n >= THRESHOLD:
        denied[h] = denied.get(h, 0) + 1
        return ('deny', reason(tool_name, n, denied[h] - 1)), dict(state, calls=calls,
                                                                   denied=denied)
    web = {'web_run': 0}
    if cls:
        toks, prev = drift_tokens(cls, tool_input), state['drift_prev'].get(cls)
        run, told = state['drift_run'].get(cls, 0), state['drift_denied'].get(cls, 0)
        drift = prev is not None and is_drift(prev, toks)
        if drift and run >= 2:
            return (('deny', drift_reason(tool_name, run + 1, told, cls)),
                    dict(state, drift_denied={**state['drift_denied'], cls: told + 1}))
        search = cls == 'search'
        if search and state['web_run'] >= WEB_BURST_MAX:
            return ('deny', burst_reason()), state
        web = {'drift_prev': {**state['drift_prev'], cls: toks},
               'drift_run': {**state['drift_run'], cls: run + 1 if drift else 0},
               'drift_denied': {**state['drift_denied'], cls: told if drift else 0},
               'web_run': state['web_run'] + 1 if search else 0,
               'web_total': state['web_total'] + 1}
    calls = (calls + [h])[-WINDOW:]
    denied = {k: v for k, v in denied.items() if k in calls}
    return None, dict(state, calls=calls, denied=denied, **web)


def stop_reason(tool_name, n):
    name = tool_name.encode('ascii', 'backslashreplace').decode('ascii')
    return (f'loop guard: ended the turn. The model made {n} tool calls in a row that the loop '
            f'guard denied (the last one {name}) and kept repeating them. Send a new message '
            'to continue.')


def budget_stop_reason(n):
    return (f'loop guard: ended the turn. The web budget for this message ({WEB_BUDGET} '
            'searches and page reads) is spent, and the model kept calling web tools instead '
            f'of answering ({n} web calls denied in a row). Send a new message to continue, '
            'for example "answer from what you have".')


def guard(state, tool_name, tool_input):
    """step() plus the stop rules: returns (decision or None, new state), decision =
    (kind, reason, stopReason or None). Two counts of denials in a row, each blind to the
    other's denials: budget denials (budget_denied; the one after BUDGET_STOP_AFTER ends
    the turn with budget_stop_reason) and every other denial (deny_run; the one after
    STOP_AFTER ends the turn with stop_reason). A call that passes, or either stop, starts
    both counts again."""
    d, new = step(state, tool_name, tool_input)
    if not d:
        return None, dict(new, deny_run=0, budget_denied=0)
    if d[1] == budget_reason():
        run = state['budget_denied'] + 1
        if run > BUDGET_STOP_AFTER:
            return (d[0], d[1], budget_stop_reason(run)), dict(new, deny_run=0, budget_denied=0)
        return (d[0], d[1], None), dict(new, budget_denied=run)
    run = state['deny_run'] + 1
    if run > STOP_AFTER:
        return (d[0], d[1], stop_reason(tool_name, run)), dict(new, deny_run=0, budget_denied=0)
    return (d[0], d[1], None), dict(new, deny_run=run)


def out_len(x):
    """Characters of text in a tool result: every string value, OUT_META keys left out."""
    if isinstance(x, str):
        return len(x)
    if isinstance(x, dict):
        return sum(out_len(v) for k, v in x.items() if k not in OUT_META)
    if isinstance(x, list):
        return sum(out_len(v) for v in x)
    return 0


def out_hash(resp):
    """Hash of the result's whole canonical JSON (durationMs left out; stdin is capped at
    MAX_INPUT), plus that JSON's length. Never the text itself."""
    if isinstance(resp, dict):
        resp = {k: v for k, v in resp.items() if k != 'durationMs'}
    canon = json.dumps(resp, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    h = hashlib.sha256(canon.encode('ascii')).hexdigest()[:16]
    return h + ':' + str(len(canon))


def out_reason(tool_name, n, ns):
    """The note; ns > 0 (a Bash or PowerShell call) adds how many more such calls end the
    turn."""
    name = tool_name.encode('ascii', 'backslashreplace').decode('ascii')
    r = (f'loop guard: this {name} result is identical to the result of {n - 1} other '
         f'different tool calls among the last {OUT_WINDOW} results. A different command '
         'that reads the same thing returns the same output. Use this result: answer '
         'from it, change approach, or report what blocks you in one paragraph.')
    if ns:
        left = OUT_STOP_AT - ns
        r += (f' The turn ends if {left} more different shell command'
              f'{"s return" if left > 1 else " returns"} it.')
    return r


def out_stop_reason(tool_name, n):
    name = tool_name.encode('ascii', 'backslashreplace').decode('ascii')
    return (f'loop guard: ended the turn. {n} different shell commands returned the '
            f'identical result (the last one {name}) and the model kept making them. Send '
            'a new message to continue.')


def post(state, tool_name, tool_input, resp):
    """PostToolUse: the output-repeat rule. Returns (decision or None, new state), decision
    = ('context', reason, stopReason or None, n, ns), n = different calls that returned
    this result among the last OUT_WINDOW counted results (this one included), ns = the
    Bash/PowerShell calls among them (0 when this call is not one: only a shell call can
    stop). Not counted: a mutation, a poll, a result that is not an object or list, or
    one with under OUT_MIN_LEN characters of text. A Bash or PowerShell result that
    reports a changed file clears the window."""
    if tool_name in MUTATION_TOOLS or not isinstance(resp, (dict, list)):
        return None, state
    if isinstance(resp, dict) and any(resp.get(k) for k in OUT_CHANGE_KEYS):
        return None, dict(state, outs=[])
    cmd = tool_input.get('command')
    if tool_name in POLL_TOOLS or (tool_name in SHELL_TOOLS and isinstance(cmd, str)
                                   and WAIT_RE.search(cmd)):
        return None, state
    if out_len(resp) < OUT_MIN_LEN:
        return None, state
    oh, ch = out_hash(resp), call_hash(tool_name, tool_input)
    kind = 'sh' if tool_name in SHELL_TOOLS else ''
    n = len({c for o, c, _ in state['outs'] if o == oh} | {ch})
    ns = len({c for o, c, k in state['outs'] if o == oh and k} | {ch}) if kind else 0
    outs = (state['outs'] + [[oh, ch, kind]])[-OUT_WINDOW:]
    if ns >= OUT_STOP_AT:
        stop = out_stop_reason(tool_name, ns)
        return ('context', stop, stop, n, ns), dict(state, outs=[])
    if n >= OUT_WARN_AT:
        return ('context', out_reason(tool_name, n, ns), None, n, ns), dict(state, outs=outs)
    return None, dict(state, outs=outs)


def prompt_reset(state):
    """UserPromptSubmit: the repeat window, the stop counts, the result window and the web
    budget count restart."""
    return dict(state, calls=[], denied={}, deny_run=0, outs=[], web_total=0, budget_denied=0)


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
            # a .stale file is a broken lock that its claimer failed to remove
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
            # Windows: a lock deleted while another waiter stats it stays "delete pending"
            # for a moment, and creating it then fails with PermissionError: busy, retry.
            try:
                if time.time() - os.path.getmtime(lock) > LOCK_STALE_S:
                    # claim by rename: of several waiters only one breaks the lock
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
    if len(raw) > MAX_INPUT:
        sys.stderr.write('loop-guard: input over 1 MB; no decision\n')
        return None
    data = json.loads(raw)
    if not isinstance(data, dict):
        return None
    ev = data.get('hook_event_name')
    prompt, after = ev == 'UserPromptSubmit', ev == 'PostToolUse'
    if not (prompt or after or ev in (None, 'PreToolUse')):
        return None  # an event this guard does not handle: no decision, no state change
    sid, tool, ti = data.get('session_id'), data.get('tool_name'), data.get('tool_input')
    if not (isinstance(sid, str) and SESSION_RE.fullmatch(sid)
            and (prompt or (isinstance(tool, str) and tool and isinstance(ti, dict)))):
        return None
    if after and 'tool_response' not in data:
        return None
    d = state_dir()
    os.makedirs(d, exist_ok=True)
    if not real_dir(d):
        sys.stderr.write('loop-guard: state dir is a link; no decision\n')
        return None
    prune(d, time.time())
    path = os.path.join(d, sid.lower() + '.json')
    lock = path + '.lock'
    if not acquire(lock):
        sys.stderr.write('loop-guard: state busy; no decision\n')
        return None
    try:
        if prompt:  # a new user message: the repeat windows and the stop count start again
            save(path, prompt_reset(load(path)))
            return None
        if after:
            decision, new = post(load(path), tool, ti, data['tool_response'])
        else:
            decision, new = guard(load(path), tool, ti)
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
    if decision and decision[0] == 'context':  # PostToolUse: a note next to the result
        out = {'hookSpecificOutput': {'hookEventName': 'PostToolUse',
                                      'additionalContext': decision[1]}}
        if decision[2]:  # end the turn; the call already ran
            out = dict({'continue': False, 'stopReason': decision[2]}, **out)
        print(json.dumps(out))
    elif decision:
        out = {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                      'permissionDecision': decision[0],
                                      'permissionDecisionReason': decision[1]}}
        if decision[2]:  # end the turn; the deny above still blocks this call
            out = dict({'continue': False, 'stopReason': decision[2]}, **out)
        print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
