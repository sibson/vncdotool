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

## The Internet tasks

Nine more tasks run on Sauce Labs' [the-internet](https://github.com/saucelabs/the-internet)
(Apache-2.0), the compose service `the-internet`, built from a pinned commit
of its repository, which Firefox reaches at `http://the-internet:5000`. They
are left out of the default `--tasks`, so recorded batches stay comparable;
name them to run them:

    make eval EVAL_ARGS="--tasks alert,drag,hover,dropdown,late"
    make eval EVAL_ARGS="--tasks login,controls,tables,editor"

The first five are one widget each, on a page that already shows it, and the
prompt names the widget. The other four are harder: the prompt states a goal
rather than the control that reaches it, and each needs several steps, with
the page changing between them.

| Task | Page | The agent must | Graded on |
|------|------|----------------|-----------|
| `alert` | `/javascript_alerts` | answer a JS `prompt()` with `vncdotool` | the line "You entered: vncdotool" |
| `drag` | `/drag_and_drop` | drag box A onto B (HTML5 drag and drop) | the box labels, swapped |
| `hover` | `/hovers` | hover the third avatar and leave the pointer there | the "name: user3" caption and its link |
| `dropdown` | `/dropdown` | choose Option 2 in a `<select>` | the select's text |
| `late` | `/dynamic_loading/2` | press Start and wait for the element | the "Hello World!" heading |
| `login` | `/` | find the login page among the examples, read the credentials it gives, and sign in | the "Secure Area" heading and "Logged in as tomsmith" |
| `controls` | `/dynamic_controls` | remove the checkbox, enable the disabled field and type `vncdotool`; both buttons act after a delay and move what is below them | the Add button that replaces Remove, and the enabled field's text, each at its own offset |
| `tables` | `/tables` | scroll to the second of two identical tables and sort it by amount due, highest first; the header shows no sort direction | the "Example 2" heading and the first two rows |
| `editor` | `/iframe` | replace the text in a TinyMCE editor inside an iframe with `vncdotool`, bold and centred | the editor's first line |

the-internet keeps no record of what was done, so these are graded from the
screen, never from the agent's reply. Before a task's first run in a batch,
the harness opens the page with the pointer parked in empty space, captures
it, solves it with a fixed `vncdo` sequence, and captures it again: those
are `references/TASK/initial.png` and `solved.png` in the batch directory.
It refuses to go on if the solved page looks the same as the unsolved one
in the task's regions. Each run starts by checking the page matches
`initial.png` in those regions. After the agent finishes, the harness runs
the task's settle step (park the pointer away from the regions; for
`dropdown` and `controls`, a click on empty space too, to drop the focus
ring; for `editor`, a click in the editor's empty space first, to clear any
selection; for `hover`, nothing), captures `graded.png` at full resolution,
and meets the goal only if every region matches `solved.png` pixel for pixel
(a channel may differ by 32), at one shared vertical offset, so a scrolled
page still passes. The offset is recorded as `offset`. `controls` gives each
region its own offset, since the order the agent does the two steps in
decides which status line is left between them.

A zoomed page fails, as does a pointer left on the hover caption itself.
`late` shows that Start was pressed, not that the agent waited: the heading
appears five seconds later either way.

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
