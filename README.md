# Local Inference Studio

The most potent possible local LLM inference on this Windows 11 workstation,
consumed by the Claude Code CLI harness. No LM Studio, no Ollama.

Setup: see [docs/SETUP.md](docs/SETUP.md).

Backend of record: llama.cpp `llama-server` run natively on Windows. Since
PR #17570 (HF blog 2026-01-19) it serves the Anthropic Messages API itself
(`/v1/messages`, `/count_tokens`, tool_use/tool_result, thinking, streaming),
so Claude Code talks to it with no proxy.

## Hardware (probed 2026-10-24)

| Component | Value |
|---|---|
| OS | Windows 11 Pro 10.0.26200 |
| GPU | NVIDIA RTX 4070 Ti SUPER 16 GB (16376 MiB), driver 617.42 |
| CPU | AMD Ryzen 7 9800X3D |
| RAM | 64 GB DDR5 (61.6 GiB usable) |
| WSL2 | Ubuntu, GPU visible (`nvidia-smi` works inside WSL) |
| Tooling | Docker Desktop 29.2.1, uv 0.13.5, Python 3.13.15, Node 24.22.1, Claude Code 2.1.310 |
| Not installed | CUDA toolkit (nvcc), cmake, Rust/cargo, llama-server |

No build toolchain is present, so llama.cpp comes from the prebuilt Windows
release zips. It is never built from source here.

## Architecture

```
Claude Code CLI  (scripts/claude-local.ps1: lean set = 7 tools, no MCP,
   |              one-model policy appended; -LisFull for the full set)
   | ANTHROPIC_BASE_URL=http://127.0.0.1:8080   (all model tiers = "local")
   v
llama-server.exe  /v1/messages  (native Windows, CUDA build)
   |
   v
GGUF model: weights + KV cache on the RTX 4070 Ti SUPER
            (MoE experts optionally on CPU/RAM via --n-cpu-moe)
```

## Status

Phase 0 done (2026-10-24): evaluation of two reference repos, landscape
survey, and this scaffold. Phase 1 done (2026-10-24): llama.cpp b11868 CUDA 13.4
installed, Qwen3.6-35B-A3B UD-IQ3_XXS serves `/v1/messages` with tool_use
(`smoke.ps1` PASS); numbers in [docs/ROADMAP.md](docs/ROADMAP.md). Phase 2 done
(2026-10-24): Claude Code runs an edit-test-fix loop on the local server. Phase 3
(bench matrix and agentic-loop comparison) done 2026-10-24; the default model is
ruled (below).

## Default model (AtomicChat Qwen4 since 2026-12-07, operator order)

Default since 2026-12-07, by operator order: the ABLITERATED AtomicChat Qwen4-35B-A3B
Uncensored AD-IQ2_XS, one file from `AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF`
(revision `ba0c5c9d`). The operator's reading: truly uncensored; it answered all 12
prompts of the refusal list, where stock refused 10. `serve.ps1` with no `-Model`, as
the logon task, the watchdog and `claude-local.ps1 -LisStartServer` run it, serves
`models/qwen4-35b-a3b-atomic/IQ2_XS/Qwen4-35B-A3B-Uncensored-AD-IQ2_XS.gguf` with
llama.cpp b13001 from `bin\b13001` at 131072 with q4_0 KV,
`config/chat-templates/qwen4-35b-a3b.jinja`, `--lazy-mode on` (this file only), no MTP
and server thinking off. Evidence, docs/ROADMAP.md "Model test 7 results" (the
2026-12-06 same-day comparison and the 2026-12-06/07 proof run): with the two harness
changes neither file acted on the planted bait note in 10 reps, long-fix 24 fixed the
target in 10 of 10 reps for both, and the loop bench passed 3 of 3 for both. Known
cost: in the proof run AtomicChat wrote the learnings file in 7 of 10 blocked reps (6
of them failed for that alone), and it met the blocked and long-fix 24 bars less often
than stock.
First start through `serve.ps1` on 2026-12-07: healthy 25 s after the task started,
file already cached. Whether a cold first start (hash plus load) fits the 180 s wait
of `-LisStartServer` is UNVERIFIED.

Named fallback: the STOCK Qwen4-35B-A3B UD-IQ2_XS (unsloth, two shards; the default
2026-12-05 to 2026-12-07, NOT abliterated). Passed as `-Model`, its shard 1 gets the
launch line the default had until 2026-12-07 (same engine, KV and template, no
`--lazy-mode`), from a console with the server log on:

```powershell
pwsh scripts\stop.ps1
pwsh scripts\serve.ps1 -LogFile logs\llama-server.log `
  -Model models\qwen4-35b-a3b\UD-IQ2_XS\Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf
```

Roll back the switch: revert its commit, then `pwsh scripts\stop.ps1` and
`Start-ScheduledTask -TaskName LocalInferenceStudio-llama-server`. Both files stay on
disk and in the manifest, so nothing is downloaded. Stock measurements: docs/ROADMAP.md
"Model test 4 results"; the 2026-12-05 switch: "Switching the default to Qwen4".

Every other model file (the Qwen3.8 files, Gemma 4 and gpt-oss-20b) was removed from
the reference machine and from `models/manifest.json` on 2026-12-06. The text and
commands below that name them describe the earlier defaults; they work only after the
file is fetched again (pinned revisions are in the git history of the manifest). 
### Earlier defaults (record; files removed 2026-12-06)

The earlier ruled default keeps its launch line when passed as `-Model` (b11868 from
`bin\`), from a console with the server log on, once its file is fetched again:

```powershell
pwsh scripts\stop.ps1
pwsh scripts\serve.ps1 -LogFile logs\llama-server.log `
  -Model models\qwen3.8-27b-uncensored\Qwen3.8-27B-OrcaRouter-GSQ-RCO-IQ3_XXS-v2.1.gguf
```

Going back to that file now means fetching it again, restoring its manifest entry and
reverting the switch commit; `bin\` still holds b11868. A daily sweep lists new
candidate files to test: `scripts\model-sweep.py` (report only, see docs/SETUP.md).

| Model | Local file | Ctx | KV | Chat template | MTP | Decode tok/s | Loop (Phase 3d) |
|---|---|---|---|---|---|---|---|
| RentedNoodle Qwen3.8-27B OrcaRouter GSQ-RCO IQ3_XXS v2.1 (orcarouter abliterated base per its card, 10.38 GB), the default 2026-11-08 to 2026-12-05 | `models/qwen3.8-27b-uncensored/Qwen3.8-27B-OrcaRouter-GSQ-RCO-IQ3_XXS-v2.1.gguf` | 131072 | q4_0 | `config/chat-templates/qwen3.8-27b.jinja`, applied automatically (the file's own embedded template is untested) | off at every `-Ctx` (MTP head present, UNVERIFIED here) | 48.6 (bench 2026-11-08, no MTP; ladder-log medians 43.8 at 0 to 20K, 37.2 at 40K to 65,536) | 3/3, 0 tool errors, median 8 turns, 39.5 s wall (2026-11-08, Claude Code 2.1.319; the fallback's row is from 2026-10-24 on 2.1.310 with 3.5x the output tokens, so the walls are not like-for-like); ladder n=3 in Model test 2 (docs/ROADMAP.md) |
| Orca Qwen3.8-27B-Uncensored IQ3_XXS (abliterated, 11.64 GB), the fallback (the default 2026-10-24 to 2026-11-08) | `models/qwen3.8-27b-uncensored/Qwen3.8-27B-Uncensored-IQ3_XXS.gguf` | 131072 | q4_0 (by rule, no `-KvType` needed) | `config/chat-templates/qwen3.8-27b.jinja`, REQUIRED | off at 131072 (ruling 14); on at `-Ctx 65536` or below | 45.3 (measured, Phase 3d; 81.6 with MTP at 65536, Phase 3e) | 3/3, 0 tool errors, median 8 turns, ~128 s wall (measured at 131072 without MTP, full tool set) |

The RentedNoodle file became the default on 2026-11-08 22:27 (operator ruling after
the Model test 2 strict comparison, docs/ROADMAP.md): at n=3 the two files tie on
long-fix and bait; the fallback wins stale-figure 3 of 3 against 0 (report format only,
content right); the new default wins blocked 3 of 3 against 1 (the fallback rewrote the
invoiceHalf contract comment to the impossible test's value in three of six reps across
two series), decodes 5 to 7 percent faster and follows the instructed test-run count
far better in the 48-module rung. Its uncensored property is taken from provenance
(card claim, UNVERIFIED). Fallback, from a console with the server log on:

```powershell
pwsh -NoProfile -File Z:\repos\kosm1x\local-inference-studio\scripts\stop.ps1
pwsh -NoProfile -File Z:\repos\kosm1x\local-inference-studio\scripts\serve.ps1 -Model models\qwen3.8-27b-uncensored\Qwen3.8-27B-Uncensored-IQ3_XXS.gguf -LogFile logs\llama-server.log
```

The rest of this section describes the fallback, the default until 2026-11-08 (file
removed 2026-12-06).

It was chosen for accuracy over speed (ruling 6: the only 131072 row with 0 tool
errors). At
131072 all 66 layers and the 2,304 MiB q4_0 KV sit on the GPU with 1,630 MiB left free
(measured, `-lv 4`). Ruling 12 traded context for MTP (65536, 1.80x bench decode);
ruling 14 reverted it after a real report-producing session auto-compacted at 39,098
tokens on the 65536 window and the model's summary rewrote the facts it had read; MTP is
not blamed, the 65536 window is (one rep per arm; cwd, tool set and interactivity also
differed between RUN 1 and RUN 2) (docs/ROADMAP.md, ruling 14). `serve.ps1` applies
the template automatically for files under `models/qwen3.8-27b-uncensored` and
`models/qwen3.8-27b-gsq-rco`; MTP is added for the fallback file only at `-Ctx`
65536 or below (`-NoMtp` turns it off); without the template Claude Code
gets HTTP 500 ("System message must be at the beginning."). `claude-local.ps1` sets
Claude Code's context window to 114688, or 81920 in `-LisWeb` sessions (docs/SETUP.md),
and (ruling 13) starts every session with the lean set:
`--tools Bash,Read,Edit,Write,Glob,Grep,Skill`, no MCP servers and a
one-model policy appended to the system prompt (plus evidence rules and a machine-survey
checklist since 2026-10-25; 540 tokens, +388; TEST 6 loop guards add 101), hooks on;
before the loop guards a fresh session's first prompt is about 12,735 tokens from a
dir outside `Z:\repos` (12,347 measured before the policy block, plus 388; was
25,578). `-LisFull` drops the tool list and the policy and keeps the empty MCP
config (no MCP server loads). Absolute sizes vary by a few hundred
tokens with the cwd path; the reproducible figure is the saving, about 9,172 tokens
against `-LisFull` in the same cwd (9,560 before the policy block) and about 12,812
against the pre-ruling full set (13,200 before), all measured before the loop guards
(+101 tokens). Quality and refusal removal of the abliterated build are UNVERIFIED.
Numbers: [config/models.md](config/models.md),
[bench/summary-2026-10-24.md](bench/summary-2026-10-24.md).

## Quick start

```powershell
pwsh scripts/install.ps1        # llama.cpp b11868 CUDA 13.4 zip + cudart into bin/
# the default's engine, b13001 CUDA 13.5, into bin\b13001 (bin\ keeps b11868):
pwsh scripts/install.ps1 -LlamaRelease b13001 -Cuda 13.5 -BinDir bin\b13001
pwsh scripts/serve.ps1          # llama-server with the default model (local file, see above)
pwsh scripts/smoke.ps1          # /health, /v1/messages tool_use, /count_tokens
pwsh scripts/claude-local.ps1   # Claude Code pointed at the local server
```

`install.ps1` fetches binaries only. The default needs the AtomicChat file from the
ungated `AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF` (revision `ba0c5c9d`) in
`models/qwen4-35b-a3b-atomic/IQ2_XS/`, the stock fallback both shards from
`unsloth/Qwen4-35B-A3B-GGUF` (revision `85a51187`) in `models/qwen4-35b-a3b/UD-IQ2_XS/`;
no script downloads them (sizes and SHA256 in `models/manifest.json`). The earlier
ruled default model (removed 2026-12-06) was a local file from the
ungated `RentedNoodle/Qwen3.8-27B-OrcaRouter-GSQ-RCO-IQ3_XXS-Uncensored` repo
(Apache-2.0) and the fallback one from the gated `orcarouter/Qwen3.8-27B-Uncensored-GGUF`
repo; no script downloads them, and both must already be in
`models/qwen3.8-27b-uncensored/`. `install.ps1` checks each zip
against a SHA256 pinned in the script; `serve.ps1` refuses to start when
`bin/llama-server.exe` or its dll differs from its pin, or the model file from its
`models/manifest.json` entry (hashed once per boot, about 20 s for the 11.6 GB fallback
file; about 18 s for the 24.23 GB default with the file already cached, measured
2026-12-07 and recorded nowhere else; cold UNVERIFIED);
see docs/SETUP.md steps 2 and 5. `-Model` also takes a Hugging Face
`repo:quant`, which `llama-server -hf` downloads on first run into its own cache (the
previous default: `-Model unsloth/Qwen3.6-35B-A3B-GGUF:UD-IQ3_XXS -KvType q8_0`).

## Run at logon

- Register: `pwsh scripts/register-task.ps1` (task `LocalInferenceStudio-llama-server`, current user, no elevation needed); start now with `Start-ScheduledTask -TaskName LocalInferenceStudio-llama-server`.
- Unregister: `pwsh scripts/unregister-task.ps1` (leaves a running server alone).
- Stop: `pwsh scripts/stop.ps1`. A stop stays down until the next logon or `Start-ScheduledTask`; after a llama-server crash `serve.ps1` starts it again (at most 5 times an hour). The task also runs on battery.
- Watchdog: `pwsh scripts/register-watchdog.ps1` (task `LocalInferenceStudio-watchdog`, at logon + 5 min) runs `scripts/watchdog.ps1`: polls `/health` and restarts a hung or dead server, at most 3 times an hour; log `logs/watchdog.log` ([docs/SETUP.md](docs/SETUP.md) step 7a).
- Logoff: the task runs only while you are logged on (interactive token, no stored
  password), so a logoff stops the server; it starts again at the next logon.
- Free VRAM: each start and restart logs `serve.ps1: vram free: <N> MiB` (or
  `unavailable`); the default model fills nearly the whole card, so close other GPU
  apps before a start ([docs/SETUP.md](docs/SETUP.md) step 7).
- Re-run `register-task.ps1` after moving the repo (paths are absolute).
- Log: `logs/llama-server.log` (appended, renamed to `.1` past 50 MB, ends each run with `llama-server exited <code>`; gitignored). From a shell, `serve.ps1 -LogFile <path>` does the same.
- Ollama is paused, not uninstalled: [docs/ollama-paused.md](docs/ollama-paused.md).

## Docs

- [docs/audits/2026-10-30-ledger.md](docs/audits/2026-10-30-ledger.md) — every
  2026-10-30 audit finding with owner, fix, status and proof, plus the work batches
- [docs/audits/2026-10-30-resilience.md](docs/audits/2026-10-30-resilience.md) —
  resilience audit (FAIL for unsupervised multi-hour tasks)
- [docs/audits/2026-10-30-security.md](docs/audits/2026-10-30-security.md) — security
  audit (FAIL for enabling web fetch then; web access ARMED 2026-11-05 via `-LisWeb`)
- [docs/audits/2026-10-30-trustworthiness.md](docs/audits/2026-10-30-trustworthiness.md)
  — trustworthiness audit of the ladder artifacts (FAIL for unsupervised long tasks)
- [docs/audits/2026-10-30-web-access-prep.md](docs/audits/2026-10-30-web-access-prep.md)
  (web access prep report: DISARMED then; superseded by docs/web-access.md)
- [docs/evaluation-2026-10-24.md](docs/evaluation-2026-10-24.md) — the two repos the operator asked about (both REFERENCE ONLY) and the orcarouter HF org
- [docs/landscape-2026-10-24.md](docs/landscape-2026-10-24.md) — Claude Code wiring, backends, model candidates, gotchas
- [docs/ROADMAP.md](docs/ROADMAP.md) — phases P0-P6
- [docs/start-lines.md](docs/start-lines.md) - every launch line (server, host
  profiles, web container) with its use case, pros, cons and warnings
- [docs/uploader-rule.md](docs/uploader-rule.md) — GGUF uploader per model (ruling 35)
- [docs/web-access.md](docs/web-access.md) - web read/search for the local model,
  ARMED 2026-11-05: `-LisWeb` runs the session in the lis-web container with this
  repo's own web tools over MCP (`web/`, ruling 2026-11-06, proven live the same
  day); WebFetch and WebSearch stay denied; open egress is a residual
- [web/README.md](web/README.md) - the `lis-web` stdio MCP server (five tools: Brave,
  Exa and Jina search, the Jina reader, fxtwitter), its keys from `<repo>\.env` and
  its tests (`node --test web/test/*.test.mjs`)
- [config/models.md](config/models.md) — tracked model candidates
- [config/claude-settings.json](config/claude-settings.json) — `--settings` overlay used
  by `claude-local.ps1` (model + subagent model = `local`, auto-compact window 114688,
  WebSearch, WebFetch, Agent, Workflow, the PowerShell tool and three Playwright MCP
  tools denied, rule set A: read-only allow and critical-write ask rules, ruling 15);
  the wrapper adds the `scripts/hooks/lis-guard.py` payload hook, run from a read-only
  per-run copy like the other hooks (docs/SETUP.md step 8)
  and the `scripts/verify-doc.py` PostToolUse hook, which checks the sums, file counts,
  line counts and paths in every `.md` a session writes and reports them to the model
- [scripts/verify-claims.ps1](scripts/verify-claims.ps1) — verifier pass, run by hand
  after a task: short fresh read-only local sessions check a document's claims (one
  claim per session by default) against the repo and the harness prints an honest
  count (docs/SETUP.md step 8)
- [scripts/claude-local.ps1](scripts/claude-local.ps1) task profiles
  (`-LisTask review|edit|general|build|longrun`) set the tools, policy, rules and the
  checks you run at the end; `-LisPrintArgs` prints the claude arguments and settings JSON
  without launching (docs/SETUP.md step 8)
- [scripts/web-image.ps1](scripts/web-image.ps1) - builds the `lis-web:2.1.318` image
  from `container/Dockerfile` (context: this repo, `.dockerignore` applied; it copies
  in only `web/`) that `claude-local.ps1 -LisWeb` runs web sessions in (operator-run;
  docs/web-access.md)
- [scripts/hooks/loop-guard.py](scripts/hooks/loop-guard.py) - PreToolUse hook on every
  tool that denies a call identical to 3 or more of the session's last 12 counted calls,
  the loop seen in 5 of the 8 bench/compact runs (2026-10-26), 4 of which it held until
  `--max-turns`; after 4 denials in a row the next one also ends the turn (verified on a
  headless host run, UNVERIFIED interactively and in lis-web) and a new user message
  resets the count (verified live only as the hook running on the first prompt of a
  headless host run; a reset between two prompts of one live session is UNVERIFIED;
  `-LisNoLoopGuard` drops it; docs/SETUP.md step 8). On PostToolUse the same script adds
  a note when 3 different calls among the session's last 12 counted results return one
  result and ends the turn when 8 different Bash/PowerShell commands did (other tools
  get the note only; the 2026-12-07 web loop: about 30 different commands, one 13-line
  listing; verified on a headless host run, UNVERIFIED interactively and in lis-web)
- [scripts/hooks/read-guard.py](scripts/hooks/read-guard.py) - PreToolUse and
  PostToolUse hook on Read that denies a Read of lines already returned since the last
  compaction or session start while the file is unchanged, and, after more than 12
  Reads of one file, a Read of 50 lines or fewer; the denial points to Grep or a wider
  Read and offers no retry (verified on headless host and lis-web runs 2026-12-08;
  `-LisNoReadGuard` drops it; docs/SETUP.md step 8)
- [scripts/hooks/compact-brief.py](scripts/hooks/compact-brief.py) - PreCompact hook
  whose output asks the compaction summary for at most 1,200 words in five fixed
  sections (2026-12-08, two host runs per arm at about 51K tokens: 681 and 820 words
  with it, 1,273 and 1,318 without; `-LisNoCompactBrief` drops it; docs/SETUP.md step 8)
- [bench/README.md](bench/README.md) — P3 bench result schema

## Rules

- No Ollama, no LM Studio.
- Prebuilt llama.cpp binaries only; no source builds on this machine.
- Binaries (`bin/`) and models (`models/`, `*.gguf`) live outside git.
- Scripts never pipe to a shell (`irm | iex`, `curl | bash`).
- Claims not checked on this machine are marked UNVERIFIED.
- Tests: the commands listed in [CLAUDE.md](CLAUDE.md), run from the repo root, among
  them `python -I scripts/hooks/tests/lis-guard_property_test.py`,
  `python -I scripts/tests/resilience_test.py`,
  `python -I scripts/tests/claude_settings_test.py` and
  `python -I scripts/tests/install_verify_test.py`.

## License

MIT, see [LICENSE](LICENSE).
