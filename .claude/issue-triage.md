# issue-triage: vncdotool

Project facts for the shared `issue-triage` skill from sibson/agent-skills.
The skill reads this file first. Edit the
process in that repo; edit this file here.

## Repository

- Slug: `sibson/vncdotool` — `OWNER` = `sibson`, `NAME` = `vncdotool`.
- Maintainer login (`MAINTAINER`): `sibson`.
- Overdue threshold: **90 days**.
- Session name: `vncdotool - Triage`.
- Evals: `.claude/issue-triage-evals/` (fixtures in `fixtures/`). See its
  `README.md`.

The backlog runs back to 2016. What makes it tractable is that vncdotool is a
*protocol client*, and its unit suite (`tests/unit/`) drives the protocol
classes directly with a mocked transport — no VNC server, no network, the
whole suite in well under a second. A reporter's TigerVNC or QEMU is out of
reach, but RFB is a byte protocol: when the report carries a `-v` log or a
byte trace, the server's misbehaviour is often replayable as bytes fed
straight into `RFBClient`.

## Release

Blockers: issues and PRs in milestone `Next release`. Milestone `Later` means
the maintainer decided it is not in the next release; no milestone means not
decided. Put the reason on the issue or PR.
due_months: 3
overdue_months: 6

## Step 1: versions to pull out

vncdotool, python and platform versions, and the VNC **server** and its
version — for this codebase the server is usually the variable that matters
most.

## Step 2: code map

- Wire protocol — handshake, security-type negotiation, encodings, server
  messages: `vncdotool/rfb.py` (`RFBClient`).
- Client commands — `keyPress`, mouse, `captureScreen`, `expectScreen`:
  `vncdotool/client.py` (`VNCDoToolClient`, plus `VMWareClient`).
- Synchronous threaded API — `connect()`, `disconnect()`, `shutdown()`:
  `vncdotool/api.py`.
- `vncdo` CLI: `vncdotool/command.py`. `vnclog` proxy:
  `vncdotool/loggingproxy.py`. Keysym table: `vncdotool/keys.py`.

## Step 3: history

Package directory `vncdotool/`. Changelog: `CHANGELOG.md` and
`changes.d/*.txt`.

```
git log -S'<symbol>' --oneline -- vncdotool/
git log -L<start>,<end>:vncdotool/client.py
grep -n '#<NNN>' CHANGELOG.md changes.d/*.txt
```

## Step 4: version dividing lines

The tree supports python >= 3.11 (CI runs 3.11–3.14). Two rewrites are the big
dividing lines: 1.1.0 (2023) was the python-3 modernization that touched
nearly everything, and 1.3.0 (2026) replaced pycryptodomex with
cryptography.io — so an auth traceback naming `pycryptodomex`, or any
python-2-era report against 0.x, is not current evidence. #90's black-capture
reports span 2017 to 2025 across both rewrites: the bug survived both.

## Step 5: recurring themes

Black or garbled captures; per-server security-type/auth negotiation
failures; hangs on exit and threading/multiprocessing trouble around
`api.connect`; key and symbol handling differences between servers; silent
disconnects and "Cannot connect" noise; encoding negotiation; the `vnclog`
proxy.

A black capture alone spans a server that never sends an update, a capture
that completes on a `PSEUDO_DESKTOP_SIZE` pseudo-rect before any pixel data
arrives (#90's trace), and an image-decode problem — three different bugs in
three different files.

Search wording: the 2017 report says "black picture", the 2023 ones say
"black screen" or "artifacts on screenshots", and `black screenshot` finds
neither end of that chain.

## Step 6: open PRs

```
search_pull_requests   repo:sibson/vncdotool is:open <NNN>
list_pull_requests     state=open
```

#323 (`Initial VNC Fence implementation`) cites only #322 in its body, yet it
is also the fix path for #66's years-old ClientFence request — a search for
`66` returns nothing. Skim the open list, ignoring dependabot.

## Running a contributor PR in the review container

Dependencies go into a named volume once, with network, from the default
branch's tree; rebuild it when `pyproject.toml`'s dependencies change on
`main`:

```
docker run --rm -v vncdotool-review-deps:/deps -v <main checkout>:/src:ro python:3.13-slim \
  pip install --quiet --root-user-action=ignore --target /deps "/src[mcp]" flake8
```

The PR's tree is exported, never checked out:

```
git fetch origin pull/NNN/head:refs/review/NNN
git archive --output=<scratch>/pr-NNN.tar refs/review/NNN
tar -xf <scratch>/pr-NNN.tar -C <scratch>/pr-NNN
```

and run with no network and nothing writable but an executable `/tmp`:

```
docker run --rm --network none --read-only --tmpfs /tmp:exec \
  -v vncdotool-review-deps:/deps:ro -v <scratch>/pr-NNN:/src:ro -w /src \
  -e PYTHONPATH=/src:/deps -e PYTHONDONTWRITEBYTECODE=1 \
  python:3.13 python -m unittest discover -q tests/unit
```

A CLI counterexample runs the same way with `python -c "import sys; from
vncdotool.command import vncdo; sys.argv=['vncdo', ...]; vncdo()"`; with no
network, a command that gets past option parsing ends in exit 10 (cannot
connect), which tells a usage error (exit 2) from an accepted address.

`python:3.13`, not `-slim`: `test_fleet_tag` needs `git`, and `fleet-tag.sh`
needs `/tmp` mounted `exec`. Anything needing a VNC server is out of reach
here: the fleet is on the network the container doesn't have. Delete the
`refs/review/NNN` ref and the scratch tree afterwards.

## Step 7: design docs

`docs/library.md` holds the one that catches people: the api module runs the
Twisted reactor in a daemon thread, a reactor cannot be restarted, and the
context manager deliberately does *not* shut it down on exit. Since 1.4.0 the
reactor and its worker threads are all daemon threads, so skipping
`api.shutdown()` no longer hangs the process at exit; a hang-at-exit report
against an earlier version is that, and not current evidence. Reports of hangs
under threading or multiprocessing still sit on this line: "the reactor is
per-process" invites the question of whether that's surfaced to the
multiprocessing user before their workers deadlock. A design note in
`docs/library.md` doesn't help someone who only ever read the CLI examples in
`docs/usage.md`.

## Outcome C: the question that unlocks most threads

The server: which VNC server, which version, and the `vncdo -v` log of a
failing run.

## Repro harness

The unit suite is conventional stdlib `unittest` — ordinary `TestCase`
subclasses, ordinary `setUp`. The traps here produce a test that silently
never ran or a run that hangs, and both look like your repro failed when it
didn't.

**stdlib `unittest`, not pytest.** pytest is neither installed nor used. Use
`self.assertEqual` and friends, not bare `assert`. Files go in `tests/unit/`
named `test_*.py`; discovery finds them, no registration.

**Trap 1 — discover `tests/unit`, never `tests`.** The runner is
`python -m unittest discover tests/unit` (what `make test` and CI run).
`discover tests` also collects `tests/functional/`, whose tests need the
Docker Compose server fleet and fail loudly without it, burying your test's
result.

**Trap 2 — never touch the reactor.** No unit test may import-and-use
`vncdotool.api.connect` or otherwise start the Twisted reactor. The reactor
runs in a daemon thread and *cannot be restarted*, so a test that starts it
poisons every test after it, and a test that waits on it can hang the run.
Unit tests drive the protocol classes directly; the reactor never spins.

**No VNC server.** Instantiate the protocol class and mock the Twisted
plumbing:

```python
self.client = client.VNCDoToolClient()
self.client.transport = mock.Mock()
self.client.factory = mock.Mock()
```

The suite type-annotates (`def setUp(self) -> None:`) and marks method mocks
with `# type: ignore[assignment]` — match that style.

### Driving the client

**Replay server bytes.** `RFBClient` buffers incoming data in `self._packet`
(a bytearray) and consumes it via `self._handler()`. Append bytes and call the
handler — this is how `tests/unit/test_rfb.py` walks the client through
handshakes and auth failures without a server:

```python
self.client._packet += (
    b"RFB 003.003\n"      # protocol handshake
    b"\x00\x00\x00\x00"   # AuthTypes.INVALID
    b"\x00\x00\x00\x1a"
    b"Too many security failures"
)
self.client._handler()
self.client.transport.loseConnection.assert_called_once()
```

For post-handshake traffic, `dataReceived(bytes)` appends and drives the state
machine in one call.

**Mock the outgoing side and assert on calls** — the
`tests/unit/test_client.py` pattern:

```python
self.client.keyEvent = mock.Mock()  # type: ignore[assignment]
self.client.keyPress('ctrl-alt-del')
self.client.keyEvent.assert_any_call(Key.ControlLeft, down=1)
```

**CLI command dispatch.** `tests/unit/test_command.py` calls
`command.build_command_list(mock_factory, 'key a'.split())` and asserts
`factory.deferred.addCallback.assert_called_with(client.keyPress, 'a')` — no
reactor, no connection.

### Shape

```python
import unittest
from unittest import TestCase, mock

from vncdotool import client


class TestIssueNNN(TestCase):
    """<symptom, one line — mechanism not story>.

    https://github.com/sibson/vncdotool/issues/NNN

    Expected: <what the reporter should have seen>.
    Actual:   <what the code does instead>.

    TRIAGE ARTIFACT -- this file is temporary. When the fix lands, move this
    test into tests/unit/<home>.py, drop the expectedFailure marker, rename
    it for the behaviour it checks rather than the issue number, and delete
    this file.
    """

    def setUp(self) -> None:
        self.client = client.VNCDoToolClient()
        self.client.transport = mock.Mock()
        self.client.factory = mock.Mock()

    @unittest.expectedFailure
    def test_<behaviour>(self) -> None:
        ...
```

The docstring's expected-vs-actual and the issue URL are load-bearing: six
months from now they are the only context anyone has. `expectedFailure` keeps
CI green, and `unittest` reports an *unexpected success* as a failure, so the
day someone fixes the bug the suite says the marker should come off.

### What is and isn't testable here

The question is **can I put the code into the state where the defect
occurs**. You cannot run the reporter's TigerVNC, QEMU or VMware, but
everything a server does to this client arrives as bytes, and bytes are
replayable. A `vncdo -v` log, a `vnclog` capture, or a quoted security-type
list is a repro kit in disguise; asking for one (outcome C) is asking for
exactly the thing that converts an issue from B to A.

Usually unit-testable: RFB message parsing and handshake/auth negotiation
(`rfb.py`), key mapping and event ordering (`keys.py`, `keyPress`), CLI
parsing and command dispatch (`command.py`), capture/expect decision logic
given synthetic framebuffer data.

The functional tier (`tests/functional/`, `make functional-test`) shells out to the
real `vncdo` against the docker-compose fleet of real servers (TigerVNC,
UltraVNC and others) under `tests/servers/` (`make servers-up`). Check whether
the reporter's server is in that fleet before concluding it is out of reach,
and don't mistake "passes against the fleet" for "fixed against the reporter's
server" unless the fleet ran the reporter's server.

Genuinely out of reach — outcome B — is behaviour that lives in the
third-party server or the environment: whether TigerVNC in shared mode ever
sends the update, a RealVNC-only security type, real network timing and
mid-session disconnects, a platform-specific thread interaction, anything
needing the reactor actually running.

### Where the test lives

Triage file: `tests/unit/test_issue_NNN.py`. Homes, by what it touches:

| Subject | Home |
|---|---|
| RFB wire protocol — handshake, auth/security types, encodings, server messages | `tests/unit/test_rfb.py` |
| `VNCDoToolClient` — key/mouse commands, capture and expect logic | `tests/unit/test_client.py` |
| `vncdo` CLI — argument parsing, command dispatch | `tests/unit/test_command.py` |
| `api.py` threaded wrapper | `tests/unit/test_api.py` |
| `loggingproxy.py` / `vnclog` | `tests/unit/test_loggingproxy.py` |
| Whole-client behaviour needing a live server | `tests/functional/` |

### Known harness limits

**`rfb.py` logs through Twisted, not stdlib logging.** `assertLogs('vncdotool')`
sees nothing from the protocol layer. Assert on behaviour (calls, state,
`loseConnection`) rather than protocol-layer log output.

**The framebuffer needs Pillow-decodable data.** A synthetic framebuffer
update has to be internally consistent (pixel format, byte counts) or you get
a decode error that looks like the bug but isn't. Crib `MSG_HANDSHAKE` and
`MSG_INIT` from `tests/unit/test_client.py`.

### Commands

```
python -m unittest tests.unit.test_issue_NNN -v      # must report expected failure
python -m unittest discover tests/unit               # everything else still green
```

Then run the lint and format checks in `AGENTS.md`; CI enforces both.

## Repro evidence beyond the unit test

For a real server, reach for the fleet in `tests/servers/` (driven by
`tests/servers/servers.mk`) before writing anything; script a byte-replay
server only when the trigger is a wire sequence no runnable server produces
(TightVNC on Windows was the #90 case, which is where the evidence rules
were learned).

## Fix PRs

Changelog fragment `changes.d/NNN.txt`: `<description> (@author, #NNN)`. #90's fix was "treat DesktopSize the way
the QEMU pseudo-rect two branches up is already treated" — the shape of a
fix with an in-codebase precedent.

## Cases behind the rules

- #593: the no-op comment the "Comment only when the reader can do something
  new" rule was written for.
- #271: a reporter quoting a triage comment, carrying its footer.
- #284: a maintainer's "which VNC server are you connecting to?" unanswered
  since mid-2024, labelled only `bug` and `help wanted` — the overdue check's
  second rule.
