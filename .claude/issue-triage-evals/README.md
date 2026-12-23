# issue-triage evals

The cases that grade the `issue-triage` skill on this repository's backlog
live with the skill, in sibson/agent-skills under
`evals/issue-triage/vncdotool/`: prompts, graders, frozen fixtures and the
script that checks this repository out at each case's pinned commit. Its
`README.md` has the case table, why the cases read fixtures and not the live
API, and how to add one.

## Running them

From a checkout of sibson/agent-skills:

```
claude plugin eval . --tag vncdotool --scaffold --allow-tools Bash \
    --no-publish --max-cost-usd 60 -j 4
```

Nothing is read from the checkout you are in: each run fetches this
repository from GitHub at its case's pin. A case can therefore only pin a
commit that has been pushed.

## What is kept here

`results/2026-08-13-iteration-1.json` is the record of the one round run
before `claude plugin eval`: three cases, each run once in a subagent with
the skill and once without, graded by the session that started them. Its
baseline for the third case followed the skill and cited it, so that column
measured nothing. The assertions it was graded against are in this
directory's history, in `evals.json`.

That third case, `open-pr-for-old-feature-request` (#66 and PR #323), has no
successor: PR #323 closed and the fence handler landed on 2026-09-06, before
this repository had the project file the skill needs.

## Keeping the project file out of the answers

Every run reads `.claude/issue-triage.md` at the pinned commit. An issue or
pull request named there as a worked example cannot also be a case.
