# Conventions

Read `ARCHITECTURE.md` before answering a question about how the package
fits together, and before a change that crosses modules: it has the module
map, the data flow, and the rules each part relies on. A fix inside one
module does not need it.

Tests are stdlib `unittest`, not pytest. Run the unit suite with `make test`
(`python -m unittest discover tests/unit`) -- note the path: discovery over
plain `tests` also collects `tests/functional/`, whose tests need the Docker
Compose test server fleet (`make servers-up`) and fail loudly without it --
they never skip, so a down fleet can't pass as green. The one exception is
the OS-hosted servers of `test_server_compat_native.py`, which CI alone sets
up: those skip off CI and fail on it (`utils.absent_server_skips`).
Unit tests need no VNC server: protocol classes are driven directly with a
mocked Twisted transport (see `tests/unit/test_rfb.py` and `test_client.py`
for the patterns).

A worktree builds its own `.venv`: every `make` target runs through `uv run`,
which syncs an editable install of that checkout into a `.venv` in the
worktree root. Never symlink another checkout's `.venv` in -- the editable
install still points at the checkout that created it, and
`tests/functional/utils.py` names the console scripts (`vncdo`,
`vnclog`) from `Path(sys.executable).parent`, so a subprocess exercises the
other checkout's code while in-process imports resolve to this one, and the
two halves of a functional test disagree about what they're testing.

Never start the Twisted reactor in a unit test. `vncdotool/api.py` runs the
reactor in a daemon thread and a reactor cannot be restarted
(`docs/library.md` documents this design), so a test that touches
`api.connect` poisons or hangs the rest of the run. The functional suite
(`make functional-test`) is the place for whole-client behaviour: every scenario
shells out to the real `vncdo` CLI via `subprocess.run` against the fleet
(`tests/servers/docker-compose.yml`) rather than calling `api.connect()`,
so a hang is contained by the kernel reaping the subprocess rather than by
anything in-process. See `specs/testing-framework.md` and
`tests/functional/utils.py`.

A comment carries one fact from outside this file -- a server's behaviour, a
constraint the language does not express, a bound another system imposes --
not a pointer to where that fact lives. A doc findable from `specs/` needs no
signpost in the source. The other direction holds too: specs and docs name
the function or class (`_expectCompare`, `VNCDoCLIFactory.requireCredentials`),
never a `file.py:NNN` line, which goes stale with the next edit above it.
Why the design is this rather than something else goes in the commit body.
Sweep the diff before committing, not the branch before opening a PR.

`~/.claude/hooks/comment-lint.sh` enforces what of that needs no judgement,
and asks a subagent to sweep a diff adding more than ten comment lines. Its
refusals carry their own reasons and escapes.

That is the whole policy at the point of writing one. The
`writing-code-comments` skill from sibson/agent-skills is the long form, for
sweeping and for the CHANGELOG, PR-body and docs cases; invoke it for those.
What is particular to this repo: `loggingproxy.py` has the shape of a comment
that earns its place -- "SetEncodings only says what the client asked for, and
a server may ignore it." The skill's vendored-code rule
does not apply to `rfb.py`, despite its outside copyright line: it follows the
same rules as every other module. Keep that line and its `LICENSE.txt` entry.

Every documented fact has one home. Before adding a fact to a doc page,
`README.md` or `docs/llms.txt`, find the page whose job it belongs to and
put it there; anywhere else that needs it links to that page, or includes
a fragment from `docs/snippets/`. A behaviour change edits the home, not
each page that mentions it. `specs/docs-structure.md` gives each page's job
and where the CLI's facts are split between pages.

Check the protocol documents before implementing anything that touches the
wire -- a new encoding, security type, message or client command. The repo
carries no copy of the spec; `DEVELOP.md` says which of RFC 6143 and
rfbproto covers what. Guessing a message layout from the surrounding code
produces something that works against one server and no other.

Keep rfbproto cloned. `docs/rfbproto/` is git-ignored, so a fresh checkout or
a new worktree starts without it -- clone it as soon as you need the spec,
without asking:

    git clone --depth 1 https://github.com/rfbproto/rfbproto.git docs/rfbproto

`docs/rfbproto/rfbproto.rst` is then greppable, which beats fetching the
rendered page a section at a time.

Ruff lints and formats, configured in `pyproject.toml`. CI runs
`uv run ruff check vncdotool tests scripts` and
`uv run ruff format --check vncdotool tests scripts`, so run both before pushing.
CI fails on a mypy error too: run `make typecheck`.
Where ruff would put a command word list or a data table one item per line,
end the statement with `# fmt: skip`; let other splits stand. No isort.

Code style, for new code; don't restyle existing code to match:

- Methods on protocol, client and factory classes are camelCase, as Twisted's
  are. Module functions are snake_case.
- Use Twisted's own hooks and names: subclass or override rather than wrap,
  even when its naming isn't PEP 8.
- Wait on a Deferred, not a flag something polls.
- Call Twisted and other libraries directly. No wrapper layer, mode, option
  or private helper until something needs it.
- A public client command starts with `log.debug("mouseMove %d,%d", x, y)`:
  its name and arguments. One that handles a secret logs nothing
  (`typeSecret`).
- Defaults are class attributes. Vary behaviour by overriding one
  (`VMWareFactory.protocol`) or adding a table entry (`KEYMAP`) before adding
  a class or a branch.
- Use a lookup table rather than a long `if`/`elif` chain.
- Put guard clauses first, then the plain path.
- Raise builtin exceptions before defining custom ones.
- Keep the main path readable in one place. A private helper needs a second
  caller, or a hard step worth naming.
- Functions are short, and so are their local names (`d`, `w, h`). A test name
  states the behaviour in a few words.
- Write short tests: a factory or helper, one action, then a check of the
  result. Prefer a fake to mocks.

Every user-visible fix gets a changelog fragment, `changes.d/NNN.txt` (or a
slug when there is no issue), in the form `<description> (@author, #NNN)`
(see `changes.d/README.md`). Don't edit `CHANGELOG.md` in a PR: the release
PR folds the fragments into it.

Tests live in topical files -- `test_rfb.py` (wire protocol),
`test_client.py` (client commands), `test_command.py` (CLI). A
`tests/unit/test_issue_NNN.py` is a triage artifact, not a permanent home: it
exists so an open issue has a runnable reproduction attached to it. When you
fix the underlying bug, move the test into the topical file, drop its
`@unittest.expectedFailure` marker, and rename it for the behaviour it checks
rather than the issue number.

A test that runs the same body over a set -- every encoding, every pixel
format, every golden fixture -- generates one case per member through
`load_tests`, rather than looping inside a single test method. A failure then
names the member in its test id (`TestRenders_corre.test_renders_every_scene`)
instead of hiding it in a `subTest` under a green-looking method, and CI
reports it without anyone reading the output. `tests/unit/test_goldens.py` and
`tests/functional/test_pixel_format.py` are the pattern: a plain mixin holding
the test body, and `load_tests` building one `TestCase` subclass per member.
Where a test crosses two sets -- every encoding against every scene --
generate the cross product, one case per pair, rather than generating one and
looping the other.

Work lands by pull request: push the branch and open one without asking.
Merging is the maintainer's call.

A pull request description is read by someone deciding where to spend their
attention, not by the archive: a title plus a few sentences saying what
changed, what a reviewer would not guess from the diff, and what was tested
that CI does not run. Under 150 words, written with the Write tool and passed
as `--body-file`. The commit bodies
already carry the full rationale, and restaging them in the description only
makes the reviewer read it twice. Findings outside the diff get a line and a
pointer, not a section.
