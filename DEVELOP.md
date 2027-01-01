## Running Tests

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```
make test
```

The functional tests exercise the real `vncdo` CLI via `subprocess.run`
against the Docker Compose VNC test server fleet, which needs to be
running. `ffmpeg` has to be installed too, to play recorded videos back:

```
make servers-up
make functional-test
```

That tests four servers at a time; `FUNCTIONAL_JOBS=1 make functional-test`
tests one at a time. `FUNCTIONAL_SERVER=x11vnc make functional-test` runs one
server's tests.

The console scripts are named by full path, taken from the directory of
the interpreter running the tests, so the CLI exercised is always the one
installed alongside it -- no `PATH` setup, and no way for another
checkout's `vncdo` to stand in. A server that isn't reachable fails its
tests rather than being skipped, so a down fleet cannot pass as green.

## Coverage

```
make coverage
```

runs both suites under coverage and writes `htmlcov/index.html`. The
targets are separate from `make test` because measuring costs runtime
that is not worth paying on every edit-run loop.

CI reports the unit and fleet tiers separately as well as combined. Two
tiers, two meanings: a fall in the unit number is a regression in the
diff, while a fall in the fleet number can also mean a server container
did not come up. Nothing is gated -- there is no threshold, and no build
fails on the number.

The OS-hosted servers (`os-servers.yml`) are a third tier, `os`: code
only a real Screen Sharing, UltraVNC or KVM server reaches. Each job
uploads its own report; the workflow is path-filtered, so a commit it
skips carries the last `os` numbers forward rather than dropping them.

The browsable report is https://app.codecov.io/gh/sibson/vncdotool --
line-by-line annotation, history, and the `unit`, `fleet` and `os`
flags graphed separately. CI uploads one Cobertura file per tier there.

`codecov.yml` turns the project and patch status checks off and
suppresses the PR comment, so Codecov observes and never votes.

`.github/scripts/coverage-summary.sh unit=DIR fleet=DIR` is what CI
runs. It writes `combined/summary.md` and prints it, so the same report
can be produced locally.

## Decode performance

Replaying a captured frame against the decode path gives two numbers:
timings, comparable only on the same machine, and call counts, comparable
anywhere.

```
make bench           # time it, touching nothing
make bench-record    # time it and append a row to bench.jsonl
make bench-report    # tabulate the rows, ARGS=--diff to compare two
```

Every recorded row carries a `machine` digest of the CPU, core count and
OS, and the report leaves the timing delta blank across a change of
interpreter or Pillow. Call counts need neither: the same fixture bytes
produce the same counts on any machine.

CI counts the base branch and the pull request with the same harness, and
comments only when they differ. The baseline is the base branch itself
rather than a recorded row, so a change stops being reported once it has
landed.

### Finding a regression that already landed

Counts are exact and reproducible at any commit, which makes them a
`git bisect` predicate. Record what the counts should be, then let
bisect find the commit that changed them:

```
git bisect start <bad> <good>
git bisect run sh -c \
  'uv run python -m tests.goldens.benchmark --counts > /tmp/c.json && cmp -s /tmp/c.json good.json'
```

where `good.json` came from `--counts` at the good commit. Timings can
bisect the same way if the regression is in how long the work takes rather
than how much of it there is, but give them a threshold rather than an
equality, and expect noise to cost a few extra steps.

`--counts` only exists from the commit that introduced it, so a bisect
reaching further back has to supply the harness rather than rely on the
one in the tree: check `tests/goldens` out of a recent ref at the top of
the predicate, since only `vncdotool/` needs to be the commit under
test.

## Slow-link performance

`make bench` leaves out the network, start-up and every wait. This runs
the real `vncdo` against a fake server behind a simulated link, and prints
time, bytes received and whether each scenario did what was asked:

```
make bench-link                               # 100 ms round trip, 10 Mbit/s
make bench-link ARGS="--rtt 20 --mbit 50"     # another link
```

To compare a change, run it in a worktree of each commit on the same
machine and put both tables in the pull request. Read `correct` first: a
wait that ends too soon looks faster. Times are comparable only on
one machine. Bytes are comparable anywhere, except in the scroll row, where
they vary with how many frames were asked for. Setting up the TCP connection is not slowed.

## Blame and reformatting commits

`.git-blame-ignore-revs` lists the reformatting commits.
GitHub's blame view reads it. For `git blame` in a checkout:

    git config blame.ignoreRevsFile .git-blame-ignore-revs

With that set, `git blame` fails in a worktree or branch that does not have
the file.

## Working with more than one checkout

Do not symlink or reuse another checkout's `.venv`. An editable install
records the path it was created from, so its `vncdotool`, and the
`vncdo` console script beside it, still point at the original checkout.
Tests run through it then pass against code from somewhere else, and a
change looks landed when it was never exercised.

## The RFB/VNC Protocol

Two documents cover RFB, and which one answers a question depends on how
far past the baseline it sits.

[RFC 6143](https://www.rfc-editor.org/rfc/rfc6143) is the normative specification. It defines RFB 3.8 and the
encodings and security types that shipped with it, and it is the one to
cite when the wire format is in dispute.

[rfbproto](https://github.com/rfbproto/rfbproto/blob/master/rfbproto.rst) is a community effort to document everything servers grew
afterwards: the later encodings and pseudo-encodings, the security types,
the message extensions, and the vendor quirks the RFC never covered.
Reach for it whenever the answer is not in the RFC -- which, for most of
what vncdotool implements, it is not.

rfbproto is a living document with no releases or version numbers, so link
a commit permalink rather than `master` when a comment depends on its
wording. It is one grep-able reStructuredText file, so clone it into
`docs/rfbproto` (git-ignored) and read it locally rather than fetching
sections over the web:

```
git clone https://github.com/rfbproto/rfbproto.git docs/rfbproto
```

Neither document describes how any particular server actually behaves; where
one is known to diverge, `specs/server-compatibility-plan.md` records what
we do about it.

## Preparing a Release

From an up-to-date, clean `main`:

1. For each Python name, `vncdo` command or option the release removes or
   changes, see who uses it in `specs/downstream.md`, and repeat its search.
1. `make release` releases the version `main` is heading to: `2.1.0.dev0`
   becomes 2.1.0. It opens a pull request with two commits. The first sets
   the version in `pyproject.toml` and folds `changes.d/` into `CHANGELOG.md`
   (preview with `make release-preview`); the second moves on to the next
   `.dev0`. The pull request lands as a merge commit once CI passes. Do not
   squash it: the first commit is the one that gets tagged. The command waits
   for the merge, then tags that commit, and the tag makes `publish.yml` upload
   to PyPI and create the GitHub release. If the wait is interrupted or a
   required check fails, run `make release-tag` once the pull request has
   merged.
1. Rename the `Next release` milestone to the version, close it, and create a
   new `Next release`.
1. blog post/twitter

Between releases `main` carries `X.Y.Z.dev0`, where `X.Y.Z` is the lowest
version the next release can have. When a change calls for a larger one, move
`main` there in a pull request, with `uv version --no-sync 2.1.0.dev0`, and
`make release` still applies. `make release-minor` and `make release-major`
bump past the version `main` carries: from `2.1.0.dev0` they release 2.2.0 and
3.0.0.

What must land first is in the
[`Next release` milestone](https://github.com/sibson/vncdotool/milestones);
`Later` holds what was decided against for that release.
