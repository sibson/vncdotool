# Server Testing Framework Design

Status: built. "Open questions / TODOs" below are follow-on work, not gaps in the
framework itself. Which servers are run, and how vncdotool gets access to them,
is in [server-compatibility-plan.md](server-compatibility-plan.md).

## Problem

vncdotool talks to many VNC server implementations and can break against one
without anybody noticing. That calls for a common set of scenarios run against
real servers, a road for evidence from servers that cannot be hosted, and
regression coverage that survives without any server at all.

## Principle

**Unit tests are the regression layer. Live servers are for smoke and
discovery. Captures are for discovery against servers that can't be run.**

Replay of recorded traffic is inherently flaky and never runs in CI. A bug
found against a live server or a capture is *distilled* into a byte-level
unit test (feed crafted bytes into `VNCDoToolClient` with a mocked
transport: no socket, no reactor, deterministic). The live tier and the capture kit are bug *sources*; the
unit suite is where bugs stay fixed.

## The three legs

### 1. Unit layer (regression)

- Protocol quirk tests: crafted server bytes driven into the client, one
  test per distilled bug. Lives in the topical files
  (`tests/unit/test_rfb.py`, `test_client.py`) per existing convention;
  `test_issue_NNN.py` remains the triage staging area.
- **Decoder golden tests**: per-encoding FBU byte sequences (raw, RRE,
  hextile, ZRLE, Tight, and so on) fed to the client, decoded framebuffer
  compared with the scene the server was shown, within the tolerance the
  fixture records. Fixture bytes are captured once (via the capture
  tool, against any server that speaks the encoding) and committed. They
  are deterministic by construction, where comparing a live server's
  screen with a golden PNG is not, and they cover each encoding rather
  than whatever one server happens to negotiate.
- `api.py` logic continues to be covered here with mocked transports.

### 2. Live fleet (smoke + discovery)

Tier 1 = the Docker Compose fleet (`tests/servers/`). Tier 2 = OS-hosted
servers on Windows/macOS runners (`os-servers.yml`).

**Scenario grid**: a small core scenario set — connect, key press, mouse
move, screenshot (and expect where a desktop renders) — implemented as
plain `unittest` test methods on the server-test mixin, one method per
scenario and one subclass per server. The method grid *is* the matrix. The
server descriptors carry what a scenario must know about a server
(`renders_desktop`, `size`, auth fields): the `vncev` event sink, for
example, renders no desktop.

Rejected: a scenario registry with capability-gated matching and generated
`test_<scenario>` methods (#341). Its other consumers never landed, and a
`capabilities` property with no caller is an unused abstraction. Revisit if a
second plain method needs the same gate.

The Docker fleet runs this grid against `SUPPORTED_SERVERS`
(`test_server_compat_docker.py`). It is the fast path: `vncdo` broken
outright fails in seconds rather than part-way through suites that take
minutes. For libvncserver-example it is also the only grid: it has no X server,
so it cannot run the scene player and the encoding and pixel-format grids
cannot reach it.

QEMU has no X server either. It reaches the encoding grid on screens `type`
asks OVMF's UEFI shell to draw, which is worth the trouble because QEMU's
Hextile, ZRLE and Tight are written from the specification rather than
shared with the rest of the fleet: the bytes on the wire are a variation the
decoders would otherwise never see. The oracle is a Raw capture of the same
screen, the firmware having no scene player and no committed PNG to hold a
capture against, so what the comparison catches is a decoder that disagrees
with our own Raw. The pixel-format grid and the decoder goldens still do not
reach QEMU.

Tier 2 keeps a subclass per server for the same reason as
libvncserver-example: beside the cursor tests, the smoke grid is the only
coverage an OS-hosted server has.

**One fleet per worktree**: two runs on one server press keys on the same
desktop, and a `servers-down` in one checkout stops the servers under a run
in another. So the make targets that use the fleet have
`tests/servers/fleet.py claim` give each linked worktree a block of ports no
other worktree has claimed. The choice is one setting, `FLEET_PORTS`, in the
git-ignored `tests/servers/.env`. Compose reads that file whenever it is
given `docker-compose.yml`, and derives both the project name and the ports
from the setting; `fleet.py` does the same for the tests, `vnclog` proxy
ports included. A test run that skips make in a worktree with no block
fails, rather than use the main checkout's servers.
`tests/servers/PORTS.md` gives the numbering and the defaults.

**Fleet identity**: a fleet can still serve another checkout's files: the
default one is shared by separate clones, and any fleet outlives the edits
made after it started. The Dockerfile bakes
committed files (the scene PNGs, `scene_player.py`, the entrypoints) into
its images, and a test would read the wrong ones back off the
wire as if they were its own. `tests/servers/fleet-tag.sh` hashes the
Dockerfile's COPY inputs, plus the Dockerfile and `docker-compose.yml`
themselves; `servers.mk` tags the images with it, and `fleet_mismatch()` in
`tests/functional/utils.py` reads the tag back off the running container, so
the mismatch fails by name in `servers-up` and in the tests that depend on
baked content.

The hash is of the working tree, because that is what `docker compose build`
bakes. Identical content hashes identically whether committed or not, which
CI relies on: `FLEET_TAG` is also the GHCR pull key that decides whether a
fleet is fetched or rebuilt.

**Execution model**: every fleet scenario runs the real command-line tool via
`subprocess.run(["vncdo", ...], timeout=N)`.

- One hang-containment mechanism for every hang class: the kernel reaps the
  child. No reactor thread in the test process, no `api.shutdown()`
  ordering, no poisoned reactor coupling tests to each other. If a client
  hangs, CI fails on the timeout instead of hanging with it.
- It exercises the command-line tool's surface (arg parsing, exit codes,
  `--cursor`, and more) as a side effect.

**Parallelism is per server.** With `FUNCTIONAL_JOBS=4`, which
`make functional-test` and CI both set, the suite `load_tests` returns runs in
four threads. Tests of one server share its screen, pointer and size, so one
thread runs them all in turn; tests of different servers share nothing but the
proxy ports in `tests/servers/PORTS.md`. A test joins a server's thread
through its class's `server` attribute, and `FUNCTIONAL_SERVER=x11vnc` limits
any run to one of them. A class without the attribute is an error; one that
drives no fleet server sets it to `None`. The threads share a process, so a
test must not change its working directory or environment.

A loaded machine makes slow repaints common, so a test waits for the scene it
asked for with `awaiting()` rather than pausing for a fixed time.

**Input verification (event sinks, not pixels)**: "did the server process
`type foo`" is asserted against an event log, never a screenshot.

- *vncev container* (client conformance): libvncserver's `vncev` as a
  compose service printing every received event; tests assert keysyms,
  press/release pairs, and order from `docker compose logs`. Verifies what
  the client put on the wire, server-independent.
- *X-side sink* (server processing): the x11vnc container runs
  `xev -root` inside, logging to stdout; tests read it via
  `docker compose logs`. Verifies the server
  translated the VNC event into a real X event, the full path. Per-server
  input quirks surface as event-log diffs.

Both are poll-a-log-with-deadline. Tier 2 has no sink yet; see open
questions.

**In-process API suite** (small, separate): the library API needs live
coverage of its *lifecycle*, not of server compatibility. That means
`api.connect`, error propagation, timeouts, and `api.shutdown` cleanliness,
tested against a single known-good container. One reactor per process means
exactly one module (`test_api_lifecycle.py`) may ever touch `vncdotool.api`
in-process; it is safe inside the shared functional discover because every
other module is subprocess-only and never touches that reactor, regardless
of run order.

`make test-api` also runs it alone. It does not fan out across
the fleet:
server compatibility is already proven by the subprocess grid.

### 3. Capture kit (discovery for unhosted servers)

For servers that cannot be run (RealVNC, Proxmox, and others), contributors
submit evidence instead of access.

**Capture tool**: `vnclog --capture-raw ARCHIVE.zip`. A contributor needs only a
released vncdotool, not a checkout. [`docs/capture.md`](../docs/capture.md) says
how to make a capture, what the archive holds, and what is stripped from it. The
bytes stay dumb, and parsing happens at replay or distill time, so the format
never needs versioning.

**Auth is stripped at capture time, before bytes touch disk.** The recorded
handshake is not the credential exchange that happened; it is a synthetic
`none`-auth one that vnclog writes in its place:

    s2c.bin:  <recorded greeting> <none-only security list>
              [<SecurityResult ok>] <recorded ServerInit onwards>
    c2s.bin:  <recorded greeting> [<chosen type: none>]
              <recorded ClientInit onwards>

The bracketed steps depend on the version the original client negotiated.
Pre-3.7 has the server pick the type in a 4-byte field, and pre-3.8 `none`
carries no SecurityResult.

Rejected: overwriting the credential bytes with zeros of equal length. "The
archive contains no credential bytes" is a stronger guarantee for a contributor
to reason about than "the credential bytes are zeros." Stripping also makes
replay a dumb byte-pusher, since any client can connect to the archived session
without a password.

Skipping the auth exchange means knowing where it ends, so a session whose auth
type vnclog has no grammar for aborts the capture. `--capture-raw-unsafe` is the
way past that, and the way to record a bug in the negotiation itself.

**Replay tool**: `vncdo-replay`, a shipped console script, two modes:

    vncdo-replay --server capture.zip    # serve the recorded s2c.bin
    vncdo-replay capture.zip             # run the recorded session.vdo

The two are separate processes on purpose. Rejected: a server that forks its
own client so one command reproduces the whole session. That makes it awkward
to point a GUI viewer at the server, or a `vncdo` invocation with an extra
command appended.

There is no security-type divergence check: a stripped archive offers
`none` and cannot diverge, and an unsafe one is served as-is and left to
desync if the live client chose differently. The handshake pacing and the
framebuffer hold are explained in `docs/vncdo-replay.md`.

No recorded capture is ever replayed in CI. One inline-bytes end-to-end
test, `tests/functional/test_replay.py`, does run in CI to guard the
server's own handshake logic. The end product of any capture investigation
is a distilled unit test with inline bytes; the capture itself is
issue-thread evidence, not a repo fixture.

## The screen-change source

Golden fixtures need a VNC server whose screen changes on demand.
`tests/goldens/scene_player.py` does it, and
[decoder-goldens.md](decoder-goldens.md) designs it along with the capture
path and the fixtures.

What it cannot do is choose the rectangles: the server decides how a screen
change becomes rects. Dictating them needs an app that marks its own,
and only libvncserver can be made to. Measured against 0.9.14, it has no
framebuffer comparator at all, so `rfbMarkRectAsModified` decides granularity
exactly, while x11vnc diffs a framebuffer it merely polls. So an example off
`pnmshow` stays the route to the cases that need a chosen layout: many
scattered rectangles, mid-session resize, and CopyRect, which marking cannot
reach at all and needs an explicit `rfbDoCopyRect`. It costs one
`cmake --build` target and one image stage, the fleet already building
libvncserver from a pinned release.

## What each suite proves

None of them subsumes another.

- **The smoke test** is the critical user journey: connect, send input,
  capture a screen. It catches `vncdo` breaking outright, and runs first.
- **The compatibility grids** drive real products, so they cover a wider
  variety of settings and behaviours than a fixture can carry.
- **The scene tests** are decoder resilience to variation in server
  behaviour, held against the image the server was actually shown rather
  than against anything our decoder produced.
- **The goldens** replay committed wire bytes offline, so any feature can be
  tested on every OS we support, and a server nobody can deploy locally or
  in CI can still be covered by someone sending us a capture of it.

## Compatibility matrix visibility

The CI grid is the matrix: server × scenario as test names, visible per
run. `README.md` (Server Support) is the hand-maintained summary. Rejected: a
generated compatibility page; revisit only if someone asks for it.

## Open questions / TODOs

- **Tier 2 input validation**: Windows/macOS have no event sink today.
  Investigate per-OS agents (AutoHotkey key listener on Windows, an event
  tap on macOS) so `type`/`move` can be verified server-side there rather
  than remaining connect/screenshot-only smoke.
- **Special keys across servers**: the vncev sink proves which keysym the
  client put on the wire, which is necessary but not sufficient. Reported
  KEYMAP bugs are about what a *server* does with that keysym, and look
  locale- or layout-dependent, so they can only be caught by driving the
  key classes (named keys, function keys, modifier combos, keypad) at every
  fleet server and reading the X-side sink. Needs a per-class matrix rather
  than the one-key-per-server smoke case that exists today.
- **QEMU scenes via a UEFI application**: a payload rather than a guest OS.
  OVMF's shell auto-runs `startup.nsh` off its boot media, so a small
  gnu-efi application (Debian packages the library) can draw a scene
  through the GOP `Blt()` protocol and read keys through
  `SIMPLE_TEXT_INPUT_PROTOCOL`, on a FAT image `mtools` builds without root
  or a loop mount. Converting the committed scene PNGs to raw BGRX at build
  time keeps a PNG decoder out of the C. Measured 2026-09-09:
  `-device VGA,edid=on,xres=256,yres=192` makes QEMU serve exactly the scene
  geometry, and the payload adds under a megabyte against the ~250MB a guest
  with Xorg costs. QEMU would then be an ordinary scene server, reaching
  both grids and the goldens through the existing pipeline rather than a
  second fixture shape. The goldens also need `vnclog_can_reach` to stop
  excluding servers behind a WebSocket, which `vnclog -s` can now dial.
- **macOS Screen Sharing input is not asserted to land**: its key and
  pointer tests check only that the session survives the event (#593).
- **Keysym-echo test surface**: the scene player
  (`tests/goldens/scene_player.py`) repaints a whole scene for each key that
  names one and for each click in a `click_targets` region, so a test can
  assert the exact pixels for those inputs. A key with no scene paints
  nothing, so the fleet cannot answer "which keysym arrived" for an
  arbitrary key, which is what the KEYMAP issues need. That needs a surface
  echoing every keystroke at a fixed position (for example, a full-screen
  `xterm`), which is image work with real flakiness risk (font rendering,
  timing) and its own spike.
- **Tighter timeouts and hostile servers**: the client bounds its own waits, so
  per-test subprocess timeouts can tighten, and the in-process API suite can
  grow misbehaving-server cases using the replay tool locally.
