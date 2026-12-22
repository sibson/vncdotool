# Architecture-doc eval

Measures whether an architecture doc helps agents, by running the same tasks
with and without it. Each task runs as headless `claude -p` in a worktree of
its own. With the doc (arm `A`), the worktree holds the doc and the
`CLAUDE.md` pointer to it. Without it (arm `B`), both are removed. A task
file names the doc, the pointer, the models and the tasks; `vncdotool.json`
is this repo's.

    python evals/docs/eval.py evals/docs/vncdotool.json setup
    python evals/docs/eval.py evals/docs/vncdotool.json run
    python evals/docs/eval.py evals/docs/vncdotool.json score
    python evals/docs/eval.py evals/docs/vncdotool.json report
    python evals/docs/eval.py evals/docs/vncdotool.json cleanup

An agent with the doc in its checkout rarely opens it, so arm `A` measures
the pointer as much as the doc. `--inject-doc` appends the doc to arm `A`'s
system prompt as well, which measures what its content does once read; its
results go to a directory of their own.

`--src` names the checkout the tasks come from, so another repository's task
file runs from here with `--src` pointing at its checkout. Worktrees and
results land outside the repo, in `~/.cache/docs-eval/<task file>`, unless
`--out` says otherwise. Fix agents may run `uv run` and `make`, so they can
run any code; question agents get only Read, Glob and Grep. A pass over
`vncdotool.json` is 76 runs and 10 grader runs, about $25.

## Tasks

A **fix** replays a merged pull request. It runs from the commit before the
pull request, with a prompt that describes the symptom and any decision the
issue recorded, but not the change. It is graded by the pull request's own
unit tests, checked out over the agent's work. `score` also runs those tests
at the base and at the fix, which should fail and pass. A fix whose
behaviour the doc already describes leaks the answer to arm `A`, so leave
it out.

Run a new fix or covered question without the doc first. Drop it if the
agents already get it right, since the doc then has nothing to add. Drop a
fix whose pull request tests fail in every arm too, unless it is also graded
by site recall or review: it measures the prompt, not the doc.

`vncdotool-cross.json` holds fixes that change several modules and the
docs. Their pull request tests pin internal names the prompt cannot state
without giving the change away, so each is also graded two other ways.
Site recall is the share of the pull request's changed files under
`vncdotool/`, `docs/` and `specs/` that the agent changed too. A fix marked
`review` gets one Opus reviewer, which sees every arm's diff, shuffled, with
the pull request's diff as a reference. It scores whether each diff
changes every place the task needs and keeps the rules the rest of the
code relies on.

A **question** asks how the code behaves, and is answered at the doc's own
commit. `covered` marks whether the doc addresses it. The uncovered ones
show what the doc costs when it cannot help. One Opus grader per question
sees every arm's answer, shuffled and unlabelled, in a checkout without the
doc, and checks each claim against the code alone.

## What the report shows

For each model and arm: fixes whose hidden tests all pass, their total
failures, cost and turns, and how many runs opened the doc. For questions:
summed scores (0-2 each) on covered and uncovered questions, claims the code
contradicts, and cost. One run per task and arm, so a single task changing
its outcome moves a whole row.
