# Agent learnings - local-inference-studio
## Standing rules
- Before push: a scoped qa-auditor pass on every built commit (warnings become a follow-up
  commit, never a silent amend); every added line passes the identity grep; every brief
  states the exact trailer (10-24: a wrong trailer and a WSL username shipped publicly).
- Git: messages go through a file (`git commit -F <abs path>`), never a PowerShell
  here-string to `-F -` or a `git log --format=%B` round trip (newlines lost); stamp
  commits from `git log`; `date` before any timestamp (memory files too). The hook guard
  reads any `-n` or one-letter count flag in a git command as skip-hooks: bare counts or
  awk ranges (11-04 `tail`, 11-09 `sed -n`).
- Quoting: PowerShell expands bare `~` before `wsl` (use `bash -c`); bash expands `$_`/`~`
  in `powershell -Command "..."` (single-quote it); `Start-Process serve.ps1` takes ONE
  string arg, `-ExtraArgLine "-lv 4"` inside (an array gives `--port 4`). Backslash/quote
  text uses Write/Edit, no heredoc or `python -c` (6x, 10-24 to 11-09).
- Tee every `bench/run.ps1` run to `bench/results/<stamp>-<label>.log`, cite it (no log =
  UNVERIFIED; a cold server's warm-up is no sample) and freeze its inputs (10-25
  lis-guard.py edit; 11-09 server swap: it benches whatever answers on 8080). GPU work is
  single-tenant: check `nvidia-smi` and port 8081 before `stop.ps1`; restore the task.
- A fit budget is serve.ps1's `vram free` start line (13.5 to 14.2 GB; the desktop holds
  1.3 to 2.0 GiB) minus `--fit on`'s 1,024 MiB, never a card's or vendor's 16 GB or 17.18
  GB; judge a fit by a decode probe and private RAM, not by loading (11-09 Gemma).
- Scripted doc edits detect `\r\n` per file before matching, apply every edit before any
  `git add` and check the diff stat against the file list (10-24: 1 of 4 shipped).
- A brief's model claim (MTP head, template, fit) is read from `config/models.md` or the
  GGUF header before dispatch and re-verified on arrival; a binary a brief forbids is
  forbidden in version probes too (version from the real-run path only, 10-26).
- Hooks: an allow prefix the hook cannot fully read is the hole (file-valued commands via
  its recogniser only; 3 failed grammars = remove the prefix; 10-25, 11-05); no decision
  on a segment with an expansion (`$`, backtick, unquoted `{}*?[]~`), the first check of
  any arg-reading rule; verbs, arguments, env-prefix filter = allow-lists.
- Test before arming: a deny rule ships with a positive oracle (random instances and
  expansion spellings must deny) and a converse one, not unit-row mutation alone (11-05
  x2); a loop, monitor or grep selector runs on a known state (c38; c51; 11-10).
- Grade a run from its artefacts on a fixed checklist (JSON `subtype`,
  `permission_denials`, call log, per-run home; end from docker `kill`/`die` and
  `history.jsonl`), never the reply (11-04), server health or memory; rank on one fixture.
  Rule A/Bs on scripted per-rep figures that move, per rung (flag `axis_exercised` false),
  never pooled (11-04 1-of-3, c51); `claude_version`/`bar_v` change = new series.
- Diagnose from the transcript before a fix: a context axis from peak prompt tokens, with
  range + requests past it (c51); a loop from per-turn hashes (same tool, input, output
  tokens = attractor; 11-09); a hook event by where it fails (in a turn = Pre/PostToolUse,
  between turns = Stop), the brief quoting the reference's firing condition (11-10); a
  search loop first against the date the session was given (12-09: a UTC container).
- A local-model prompt names a mechanical route for what it must generate or check, plus a
  stop condition and fallback: its attractor is to copy or re-explain (11-09, 11-10).
- Every figure, count, tool order or quoted string in a doc or brief is copied from a
  named artifact in its order, after reading the field's definition (c34
  `permission_denials` holds commands; c51 `lines_removed` = git diff count). A behaviour,
  order, timing or mechanism claim is measured first and names its log line or read-back,
  else UNVERIFIED (c32; c34 pager; c45 14.7 MB fetch; 11-09; 11-10).
- A change re-runs every CLAUDE.md test that reads a file it touches, docs-only or not:
  lis-guard_test scans every repo script (11-04), install_verify_test checks the manifest
  `default` against serve.ps1's `-Model` (11-08), lisweb_test pins ps1 docstrings (c73
  left HEAD failing until c74). Never hex-escape a guarded literal.
- Walk what a boundary trusts, not its residuals: the host (each loopback port behind
  `host.docker.internal`, a real work dir), each mount by owner (c39), the helpers an
  allow calls (W-19 `\@`), every lookup through a newly writable dir (11-10); scope an
  allow or deny to where its premise or threat holds (W-19 LIS_CONTAINER=1; 11-10).
- A guard change ships with a differential audit (old vs new hook over adversarial
  spellings, both profiles, three cwds) and a mutant table (11-10 W-25, W-19). A "which
  host" rule judges by allow-list (every target word a loopback URL, option values skipped
  via a valued-option table) and rejects every prefix the tool interprets (`:` pathspec,
  `-`, `~`, `--expand-`); a settings deny is dropped only after each spelling it caught is
  run through the hook (a settings deny beats a hook allow: read `toolDenialKind`).

## 2026-10-25 to 11-07 - recon runs, lis-guard audits, MTP A/B, hook copies, lis-web
- **Mistake:** missed NTFS tunneling (recreate in 15 s keeps birthtime) -> judge birth
  AND mtime, the command's writers and all groupings; grep `[WARN]` before LANDED;
  prove "next start" by restart logs, not `/health`.
- **Mistake:** `ls -la .env` (reads denied) -> check `keys present:`; a `defaultMode` pin
  called a lock untested (Shift+Tab); mounts are the control, not a regex secret filter.
## 2026-11-08 - engine research, model survey, model test 1, default switch
- **Mistake:** an aggregate dropped `attn_k`/`attn_v` -> verify per item; read a GGUF's
  tensor table before ranking a file; the "past 64K" rung peaked at 49,092 -> check it.
- **Mistake:** the advice never said the candidate was STOCK and the default
  abliterated -> list every property the candidate lacks before recommending a swap.
## 2026-11-09 to 11-11 - icon proof, Gemma trial, web loop guards, W-19/W-25, zoom
- **Better:** a server-starting launcher runs after every refusal and before any
  per-start secret read; a serve.ps1 trial clears the stop marker, so the watchdog
  relaunches the default about 3 min later (check /props).
- **Mistake:** wrote "the shortcut carries the switch" before the .lnk was edited, and
  asked for a trial of a switch the shortcut did not pass -> read the shortcut's launch
  line and claim an operator artifact only after a timestamped read-back.
- **Mistake:** asked the local model to invent 10 legal chess positions (it copied two,
  17 times) -> give it a mechanical route; briefed a Stop hook for loops that ran
  inside one turn -> read the transcript for where the event fires.
- **Mistake:** two pins in one brief could not both pass -> run the pins against each
  rule before sending; an env listing printed a key value -> names only.
- **Mistake** (auditor): hooks run as bare `python` with model-writable dirs first on
  PATH = fail-open; a temp dir pruned by mtime with no link check = a deletion
  primitive -> absolute interpreters, lstat, prune only state-shaped names.
- **Mistake:** four build rounds on one spelling class (3-strike line) -> the allow-list
  rewrite was the fix; probe the tool itself on loopback to settle a spelling dispute.
- **Mistake:** hand-rolled transcript counts (8 compactions, real 4) -> figures for docs
  come from `scripts/web-readout.py`; a 75-char subject shipped -> `awk 'length>72'`
  on the whole message file.
- **Avoid:** dangerous-looking literals in a new repo test (lis-guard_test walks every
  script); fragment asserts on a PowerShell `throw` (the error view echoes the source).
- **Mistake:** shipped `-LisNoMouse` on a string match in the binary -> read the code
  that gates the behaviour, say UNVERIFIED until the operator's run; never probe the
  client's main screen in an offline container (nothing learned, stuck containers).
## 2026-11-21 and 12-04 - Inkling 2 Mini and stock Qwen4 tests on side engines
- **Mistake:** "does not fit" from context probes -> run `llama-fit-params` first
  (`-ub 32` made it fit); read pending operator messages before any server start.
- **Mistake:** ran a harness on a new template with no client-shaped request first
  (0 of 3 on a template raise) -> one real request, and read the server log on a 500.
## 2026-12-05 - five abliterated Qwen4 files, trial default switch, icon failure
- **Avoid:** recommending a candidate from speed, tools and loop alone (bait split the
  files one way, the rest of the ladder the other) or from a keyword refusal counter
  (CHiPS: 0 counted, 3 of 12 dodged): read the replies, run stock on the same list.
- **Better:** 3 reps that disagree with the incumbent get a 10-rep rerun on both, same
  client and day, before any verdict (0 of 3 became 1 of 10 against 10 of 10).
- **Better:** a default switch changes only what no arguments resolve to and keeps
  every named file's launch line byte-identical (HEAD-vs-new `-PrintArgs` compare);
  rollback is one revert. Each operator go-ahead for a swap is spent once used.
- **Mistake:** called the desktop icon "ready" after proving only the server (Docker
  was down) -> prove "ready from X" by the X path itself, or name the unproven links.
## 2026-12-06 - two more abliterated Qwen4 files, older models deleted, daily sweep
- **Mistake:** filtered model files by total size -> fit comes from the GGUF header:
  file bytes minus `per_layer_token_embd` (off the card) plus about 3 GB at 131K; it
  predicted two new peaks. Scan headers by range request before any download.
- **Mistake:** an unbounded mutation brief sent 2 requests to the live server, and two
  fixes were pushed on a green suite -> mutate in-process; audit every fix round.
- **Mistake:** three designs for a scorer exemption (bait.py: a refusal note quoting
  the URL) each failed audit on a new evasion -> 3 strikes, stopped. Never loosen a
  bar by proving later calls harmless; keep the bar, add a report-only flag to read.
## 2026-12-06 to 12-07 - stock vs AtomicChat, harness changes, AtomicChat default
- **Mistake:** quoted transcript figures from memory (31 edits, really 24; bait "3 of
  10", really 2) and put a figure in a brief that no artifact held -> count from the
  transcript or the result JSON before stating; a brief cites named artifacts only.
- **Avoid:** reading a 10-rep before/after drop as an effect (blocked 6 to 4): split
  the miss by bar part first (pair choice, learnings-file write), then A/B one change.
- **Better:** name the user-scope instructions when reading a ladder scope miss: the
  learnings-file write was most of AtomicChat's blocked misses, not a capability gap.
## 2026-12-08 - MTP trial, read-guard and compact-brief (`cc5d7e5`)
- **Mistake:** briefed a guard whose denial promised a retry while a second guard
  (loop-guard, parallel, deny wins, counts denied calls) could deny it: two audit FAILs
  and three patches -> a guard never promises what another hook decides; before the
  brief, list every hook on the same event and run the design through all of them.
- **Better:** an audit of a deny rule searches call sequences through ALL real hooks
  against a model of what the agent holds; a replay of one hook alone missed it.
- **Mistake:** a bench at empty context said MTP +19 %; at 104K it was -6 % -> measure
  speed features at the depth sessions run at (15K to 104K), not only `bench/run.ps1`.
- **Avoid:** a live hook proof where the model batches both calls: tell it to wait for
  each result. Short ids like `nc` in tests trip lis-guard.
## 2026-12-09 - a web session that never wrote its deliverable (build profile)
- **Mistake:** blamed the `edit` profile from a transcript (the replay failed too; 81920
  fixed it) and called the map "finished" from files plus a syntax check (it threw on
  load) -> replay before naming a cause; run the deliverable's code once before "works".
- **Avoid:** a read-only mount inside a writable Windows bind (`/work/.CLAUDE` passes).
