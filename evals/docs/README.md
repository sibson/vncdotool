# Architecture-doc eval

Measures whether an architecture doc helps agents, by running the same tasks
with and without it. Each fix runs as headless `claude -p` in a checkout of
its own; questions share one per arm. A checkout is a new repository with one
commit, since Claude Code shows an agent recent commit subjects and lets it run
`git show`, which reach both the doc and the merged fix. With the doc (arm
`A`), the checkout holds the doc and the
`CLAUDE.md` pointer to it. Without it (arm `B`), both are removed, along with
every other mention of the doc, since an agent that reads of a missing file
spends turns looking for it. The task file lists those as `mentions`, and
`setup` stops if one is left. A task file names the doc, the pointer, the
models, the source directories (`site_dirs`) and the tasks; `vncdotool.json`
is this repo's, `redbeat.json` is sibson/redbeat's.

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
file runs from here with `--src` pointing at its checkout. Checkouts and
results land outside the repo, in `~/.cache/docs-eval/<task file>`, unless
`--out` says otherwise. Fix agents may run `uv run` and `make`, so they can
run any code; question agents get only Read, Glob and Grep. Neither can read
the source checkout, where the doc still is.

Every task runs `--runs` times in each arm, 3 unless told otherwise. `run`
picks up where it stopped: it skips a finished run and repeats one that ended
in an error, such as a usage limit. `score` refuses to start until every run
has finished. At 3 runs, `vncdotool.json` is 228 agent runs and 30 grader
runs, about $75. `vncdotool-cross.json` is 180 and 45, about $79.

## Tasks

A **fix** replays a merged pull request. It runs from the commit before the
pull request, with a prompt that describes the symptom and any decision the
issue recorded, but not the change. It is graded by the pull request's own
unit tests, checked out over the agent's work. `score` also runs those tests
at the base and at the fix, which should fail and pass. A fix whose
behaviour the doc already describes leaks the answer to arm `A`, so leave
it out.

Run a new fix or covered question without the doc first: `setup` and `run`
with `--arm B --runs 1` and an `--out` of its own. Drop it if the agents
already get it right, since the doc then has nothing to add. Never reuse those
runs in the comparison: tasks kept because arm `B` failed would make arm `B`
look worse than it is. Drop a
fix whose pull request tests fail in every arm too, unless it is also graded
by site recall or review: it measures the prompt, not the doc.

`vncdotool-cross.json` holds fixes that change several modules and the
docs. Their pull request tests pin internal names the prompt cannot state
without giving the change away, so each is also graded two other ways.
Site recall is the share of the pull request's changed files under the task
file's `site_dirs` that the agent changed too. A fix with
`places` lists what the task has to change, one behaviour, help text, doc or
spec each, taken from the pull request's diff. For each run one Opus reviewer
sees every arm's diff, shuffled and without any edit to the doc, with the
pull request's diff as a reference. It says which places each diff leaves
undone or half done, and what the diff breaks. The score is the share of
places done, worked out from that list: a reviewer asked for an overall
score gives full marks to a diff whose missed docs it has just listed.

A **question** asks how the code behaves, and is answered at the doc's own
commit. `covered` marks whether the doc addresses it. The uncovered ones
show what the doc costs when it cannot help. One Opus grader per question
sees every arm's answer, shuffled and unlabelled, in a checkout without the
doc, and checks each claim against the code alone.

`venv` on a fix, and `question_venv` for the questions, list packages to
install in the checkout: for a commit that `uv run` cannot build, or so that
answers and graders can read a dependency's source.

## What the report shows

For fixes and for questions, three tables:

- each model and arm: the mean per task, with the lowest and highest of the
  runs, and how many runs named the doc in a tool call;
- the arm with the doc minus the arm without it, with a 95% interval, and how
  many task and model pairs came out better, the same or worse;
- each task's value in every run.

The interval is a bootstrap that resamples the tasks, then the runs within
each task. An interval that spans zero means the passes do not show a
difference. With five fixes it is rough, and tends to be too narrow. Read
failing PR tests beside the per-task table: one task whose tests pin internal
names can carry the whole difference.
