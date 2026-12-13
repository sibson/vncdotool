# Agent usability eval

Headless agents drive a real desktop through `vncdo` or `vncdo-mcp` and are
graded on what they got done. The desktop is the `desktop` service of
`tests/servers/docker-compose.yml`: TigerVNC at 2560x1440, openbox and a
tint2 panel, and Firefox ESR open on a small web app, `webapp/app.py`. It
sits behind the compose `eval` profile, so the test fleet and CI never
build it.

    make eval
    make eval EVAL_ARGS="--tasks slider,canvas --conditions haiku:cli,sonnet:mcp"

Each run costs real money: a Haiku pass over every task through both
surfaces is a few tens of cents, a Sonnet run $0.3--1.

## Tasks

| Task | The agent must | Graded on |
|------|----------------|-----------|
| `form` | submit the sign-up form: a text field, a `<select>`, a checkbox | `/state` |
| `orders` | find Order #4127 in a long list and report its total | the stated answer |
| `slider` | get past a cookie banner, set a range slider to 70 | `/state` |
| `canvas` | read a code drawn on a `<canvas>` and type it in | `/state` |
| `script` | submit the form and leave `outputs/form.vdo` replaying it | `/state` after a restart and a replay |

The web app records what was done at `GET /state` (published on host port
5961) and clears it with `POST /reset`. The harness restarts the container
before every run instead, which also gives Firefox a fresh profile.

## Conditions

`--conditions` takes `MODEL:SURFACE` pairs. `MODEL` is a `claude --model`
alias, run as `claude -p`, or an `oc-*` name from `OPENCODE_MODELS`, run
as `opencode run`. `SURFACE` is `cli` (`vncdo` allowed in Bash) or `mcp`
(`vncdo-mcp` connected; the `script` task also gets `vncdo`).

## Tracking improvement

`make eval-record` runs every task twice per condition and appends each
graded run, minus the agent's answer, to `evals/history.jsonl` with the
commit, branch, whether the tree was dirty and the installed vncdotool
version. A batch is named by its `--out` directory, so give one a name
worth reading (`--out /tmp/evals/fixes`). Record from a clean tree, so the
commit names the code that ran.

`make eval-results` turns the history into `RESULTS.md`, the scoreboard to
read and to paste into a pull request: a row per batch and condition, then
per task, with goals met, and per-run means of turns, vncdo errors,
`settled: false` screenshots, allowlist denials, cost and seconds, each
marked with its change from the batch before. Commit it with the history.
`make eval-report` prints the same comparison in the terminal.

The harness measures whichever vncdotool its interpreter imports, with that
checkout's `docs/llms.txt` and commit, so an older release runs under
today's harness from a worktree of it:

    git worktree add ../vncdotool-old OLD_COMMIT
    uv run --project ../vncdotool-old python evals/run.py --record --repeat 2

## Output

Run directories land outside the repo (`--out`, by default under the
system temp directory), so the repo's `CLAUDE.md` stays out of the agents'
context. Each holds `transcript.jsonl`, `calls.txt` (every tool call with
the start of its output), `final.png` and `result.json`; `results.jsonl`
collects the records. A record carries the grade, turns, cost, seconds,
and friction counts over the agent's VNC calls: usage errors, connection
errors, timeouts, and screenshots that came back `settled: false`.
