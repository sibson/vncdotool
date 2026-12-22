# Server Compatibility Plan

Compatibility with the many VNC server implementations in the wild is an
ongoing challenge for vncdotool. This document takes stock of the current
state, maps the gaps to the failures users actually report, and lays out a
phased plan to close them.

## Current state

**Protocol surface implemented in `vncdotool/rfb.py`:**

| Area | Supported | Notes |
|---|---|---|
| Protocol versions | 3.3, 3.7, 3.8 + quirks: 3.889 (Apple ARD), 4.0 (Intel AMT), 4.1/5.0 (RealVNC) | Unknown versions are logged but negotiation picks the highest known version ≤ server's |
| Security types | None (1), VNC Authentication (2), VeNCrypt (19), ARD Diffie-Hellman (30) | VeNCrypt covers every TLS-backed subtype; bare Plain is refused as cleartext, SASL and Ident are unimplemented. Anything else → "no security type in common" and disconnect |
| Encodings | Raw, CopyRect, RRE, CoRRE, Hextile, ZRLE, Tight | No TRLE; Tight's unimplemented parts are in `docs/vncdo.md` (Encodings) |
| Pseudo-encodings | Cursor, PointerPos, DesktopSize, ExtendedDesktopSize, LastRect, QEMU Extended Key Event, JPEG Quality Level | Fence is answered but not offered, and never initiated; no ContinuousUpdates, Extended Clipboard |
| Transports | TCP, Unix socket, WebSocket (`ws://`, `wss://`), TLS via VeNCrypt | An X509 certificate is verified against the address dialled, so VeNCrypt over a WebSocket URL has no hostname to check and is refused |

**Test coverage:** unit tests with hand-crafted byte strings and decoder
goldens. The `servers` job of `ci.yml` runs the functional suite on every
pull request against the fleet in `tests/servers/docker-compose.yml`.
`os-servers.yml` runs it, path-filtered, against the Windows, macOS and
Linux-native servers.

## What actually breaks, per the issue tracker

- **Unsupported security types**: #310 reports `(19, 129, 5)`, so that
  server offers VeNCrypt alongside RA2 rather than RA2 alone, and picking
  19 is enough — the fleet's wayvnc proves the case. Proxmox and other
  TLS-fronted servers need VeNCrypt: #138. RA2 itself is still
  unsupported, so a server offering only 5/129 fails.
- **Unsupported encodings**: servers that assume Tight support: #264,
  closed by Phase 2.1.
- **Pixel-format assumptions**: black or corrupted captures when a server
  ignores the client's `SetPixelFormat` or uses a format outside what
  `vncdotool/pixelformat.py` maps: #90, #275. The ZRLE decoder (still on
  the old `rfb.py` path, not yet migrated to `vncdotool/decoders/`) hard-codes
  3-byte compressed pixels (32bpp/depth-24/little-endian only). This part
  is still open. The rest of this bullet is resolved: the decoder refactor
  (#402–#430) fixed both CoRRE bugs and implemented real `CopyRect` as part
  of moving RRE/CoRRE/CopyRect onto the `vncdotool/decoders/` registry
  (#405); the pinned-failure tests that tracked them
  (`tests/unit/test_decoder_bugs.py`) were retired in the same change. Raw
  now blits its bytes directly (#430) with no pixel-format conversion step
  and no TODO marking the gap. Conversion is still unimplemented, just no
  longer flagged in a comment.
- **Hangs instead of errors**: when negotiation or decoding goes wrong the
  reactor keeps waiting forever and the API never returns: #322 (silent
  disconnect/hang against shared TigerVNC), #284 ("Stopping factory" with
  no diagnosis), #262, #146. One concrete suspect: `ServerCutText` length
  is parsed as *unsigned* (`!xxxI`), but TigerVNC's Extended Clipboard
  sends a *negative* length, which vncdotool then treats as a gigantic read
  that never completes.
- **Missing protocol features users need**: SetDesktopSize (#301, since done),
  ContinuousUpdates/Fence for sync and capture performance (#66, #201,
  #273), WebSocket transport (#259), choosing depth/encoding from the
  command-line tool (#167, #168), QEMU keysym gaps for symbol characters
  (#269).

Two structural problems underlie all of these:

1. **Regressions go unseen without a fleet.** A change that breaks a
   server CI does not run ships silently, and a fix for one server can't
   be verified against the others; Phase 0's fleet is the answer.
2. **Failures are silent.** The protocol layer's default response to
   anything unexpected is `log.msg(...)` + `loseConnection()`, which the
   blocking API surfaces as an eternal hang rather than an actionable
   error.

## The plan

### Phase 0, Measure: a server compatibility matrix in CI

Goal: every change runs the same scenario suite against a fleet of real
servers, and the results are visible.

The framework itself is designed in
[testing-framework.md](testing-framework.md), which
supersedes this section's original sketch on several points. Summary:

- **Unit tests are the regression layer; live servers are for smoke and
  discovery.** Recorded traffic never replays in CI. Bugs found live or
  via capture are distilled into byte-level unit tests, and per-encoding
  decoder golden tests (crafted/captured FBU bytes → pixel-exact
  framebuffer assertions) replace live golden-PNG comparisons.
- A small core scenario grid (connect, key press, mouse move, screenshot)
  runs as plain `unittest` methods against every fleet server, each
  scenario executed via `subprocess.run(["vncdo", ...], timeout=N)` so a
  hanging client fails CI instead of hanging it. Input is verified via
  event sinks (a `vncev` container; `xev`-style logs inside X-based
  containers), not pixels.
- Fleet targets: **TigerVNC**, **x11vnc**, **wayvnc**, **QEMU**,
  containerized **LibVNCServer examples**, and for WebSocket
  **KasmVNC** and **Selenoid**; TightVNC later. The native libvncserver
  source build and the pexpect harness are retired. A websockify or noVNC
  bridge is not a target: it fronts one of these servers with a transport
  vncdotool already exercises against servers that speak it themselves,
  and a `vncdo` user dials the server rather than the bridge.
- The capture kit (`vnclog --capture-raw`, strip-at-capture) plus an
  in-repo replay tool cover servers that cannot be hosted, providing
  discovery evidence, not CI fixtures.
- A generated `docs/compatibility.rst` is **not** a requirement; the CI
  grid is the matrix, plus a hand-maintained caveats table here.

How the servers themselves are obtained, pinned, and kept current (for
local dev, CI, and gold-file creation) is covered in
[Acquiring and maintaining server access](#acquiring-and-maintaining-server-access).

Acceptance: CI shows a per-server pass/fail grid driven by the Tier 1
compose fleet; the proxy command-line tool has a `--capture` mode;
decoder golden unit tests exist for at least the encodings LibVNCServer
and TigerVNC negotiate.

### Phase 1, Robustness: fail loudly, never hang

Goal: an incompatible server produces a clear, specific error in seconds,
not an infinite hang. This converts every future compatibility gap from a
debugging session into a good bug report.

- Add a negotiation timeout and surface **structured exceptions** through
  both `api.connect()` and the command-line tool:
  `UnsupportedSecurityTypes(types)`,
  `UnsupportedEncoding(enc)`, `AuthenticationError` (exists), each naming
  the server version string and what it offered. (#262, #284, #322, #146)
- Accept any server protocol version: per RFC 6143 §7.1.1, treat anything
  ≥ 3.8 as 3.8 and unknown intermediates as the nearest lower known
  version, logging the oddity instead of refusing. Keep the quirk table
  for versions that change semantics (ARD).
- Handle `ServerCutText` with a signed length and ignore Extended
  Clipboard payloads gracefully instead of misreading them as a huge
  unsigned read (prime suspect for #322).
- ~~Fix the CoRRE decoder bugs~~: done in #405. Still open: enable
  `PixelFormat.VALIDATE` in tests.
- On unknown rectangle encodings, include the encoding name/number and the
  negotiated list in the error so reports like #264 arrive pre-diagnosed.

Acceptance: killing/misbehaving the server in any functional scenario
fails the API call with a descriptive exception within the timeout; new
unit tests cover version quirks, signed cut-text lengths, and CoRRE.

### Phase 2, Cover the servers people actually run

Goal: the default configurations of TigerVNC, TightVNC, UltraVNC, QEMU,
and TLS-fronted servers work out of the box. Ordered by expected impact:

1. ~~**Tight encoding**~~: decoding done (#264), see `tight-encoding.md`.
   Still open: Tight auth type 16 negotiation, which TightVNC requires
   before falling back to VNC auth.
2. ~~**VeNCrypt security type (19)**~~: done, every TLS-backed subtype.
   Bare Plain is refused by design, SASL and Ident are unimplemented.
   The wayvnc case in #310 is measured, not inferred: the fleet runs one,
   and it is the only server there offering `X509Plain`. Still open:
   whether it covers Proxmox (#138).
3. **Pixel-format correctness pass**: generalize the ZRLE compressed-pixel
   reader for bpp/endianness, implement Raw/RRE/Hextile conversion from
   any server-native true-color format to the client's working format,
   and support color-map mode (`SetColourMapEntries` is parsed today but
   discarded by the client layer). Property-based tests render reference
   images through every decoder × pixel-format combination. (#90, #275,
   #168)
4. **UltraVNC MS-Logon II (113/116)**: documented, implemented in other
   open clients; moderate effort.
5. **RealVNC RA2/RA2ne (5/6/13)**: partially reverse-engineered in other
   clients; spike first, and if infeasible, detect it, and print exact
   instructions for switching the server to "VNC password" mode. (#310)

Acceptance: the Phase 0 matrix gains passing columns for TigerVNC (TLS),
TightVNC (Tight encoding negotiated), and QEMU; screenshots verified
pixel-exact against reference images for every supported pixel format.

### Phase 3, Protocol features that modern servers expect

- ~~**ExtendedDesktopSize** pseudo-encoding + **SetDesktopSize** client
  message (#301)~~: done, as the `resize` command.
- **ContinuousUpdates**, and *initiating* Fence, for reliable
  synchronization and faster captures (#66, #201, #273). Answering a
  server's fence already ships; the encoding stays unoffered until a
  `--fence` flag and command give it a caller.
- **Extended Clipboard** (beyond the Phase 1 "don't hang" guard) for
  non-Latin-1 text.
- ~~**WebSocket transport** (`ws://`/`wss://` server addresses) targeting
  noVNC and Proxmox~~: done in #259, as `vncdotool/websocket.py` on
  autobahn, and exercised against QEMU's built-in server, Selenoid's Go
  bridge and KasmVNC. `vnclog`'s outbound leg (`-s ws://...`, for
  `--capture-raw` against a server only reachable that way) dials through
  the same tunnel now too. Still open: #138 is a Proxmox auth problem this
  does not touch, and nobody has run either against a real Proxmox host to
  find out.
- **Keysym audit** against QEMU/KVM for symbol characters and layouts
  (#269, #65).

### Phase 4, Keep it working

- Maintain the hand-written caveats table in this doc; revisit
  auto-generation only if someone asks for it.
- Add a "compatibility bug" issue template asking for server product +
  version, and a one-liner to record a `vnclog --capture-raw` archive;
  each confirmed bug contributes a distilled unit test before it is
  closed.
- Add `server:<name>` issue labels and a `vncdo probe`-style diagnostic
  command that connects, prints the server version string, offered
  security types, and negotiated encodings, then exits: it is the first
  thing to ask any reporter to run.
- Slower matrix jobs (QEMU with a real guest image, the Tier 2 OS
  runners) run change-triggered behind path filters (never on a
  schedule), keeping PR CI fast and idle-repository cost zero.

## Acquiring and maintaining server access

The matrix, the gold files, and every phase after them depend on one
operational question: how does vncdotool get and keep access to the
servers it claims to support? The answer is three tiers with different
acquisition models, plus a shared reproducibility discipline.

**Guiding principle: live servers beat recordings, always.** A recorded
capture proves vncdotool *once* interoperated with one version of a
server; a live test proves it *still* does. Captures are therefore
discovery evidence for servers that cannot be run live. They are never a
substitute where live access is possible, and never CI fixtures: the
durable regression floor is the unit test distilled from them
(see [testing-framework.md](testing-framework.md)).
Concretely:

- Every server sits at the **most-live tier it can occupy**, and tier
  assignment is revisited as circumstances change: a new container image,
  a licensing change, or emulation making a Tier 3 server runnable
  promotes it to Tier 1/2.
- Promotions are actively pursued. For example, RealVNC on Raspberry Pi
  OS (today's canonical Tier 3 case) is a candidate for a live CI job
  via a QEMU-emulated Pi OS image on an ubuntu runner; if that works it
  leaves Tier 3 entirely.
- Where both exist, the live run is the source of truth for the
  compatibility matrix; captures serve discovery and as source material
  for unit-level decoder golden bytes, refreshed *from* live runs where
  possible rather than treated as an independent authority.

### Tier 1, Containerized Linux fleet (fully owned, fully reproducible)

TigerVNC, x11vnc, wayvnc, QEMU, LibVNCServer examples, KasmVNC, Selenoid
and later TightVNC are all runnable on Linux, so vncdotool owns them
outright as a **Docker Compose fleet**. (QEMU here is a containerized
guest for local-dev convenience: Docker Desktop has no `/dev/kvm`, so it
runs TCG-only and boots slower; the CI-real, KVM-accelerated QEMU
coverage lives in Tier 2 below, run raw on the runner rather than in a
container.)

- One `tests/servers/docker-compose.yml` defines a service per
  server × configuration (`tigervnc`, `tigervnc-auth`, `tigervnc-tls`,
  `x11vnc`, `qemu`, …), each on a distinct localhost port, each **pinned by
  image digest**. Where no trustworthy upstream image exists, a small
  in-repo Dockerfile under `tests/servers/<name>/` pins the package or
  source-tarball version instead: vendored Dockerfiles are preferred over
  third-party desktop images that aren't under vncdotool's control.
- `make servers-up`, `make servers-down`, and `make server-<name>` wrap
  compose so contributors never need to learn the fleet's internals; the
  same compose file is what the CI matrix jobs run. **Local dev and CI use
  identical bytes.**
- The native `libvncserver.mk` source build is retired: LibVNCServer's
  example servers (and `vncev`, the event-sink verifier) join the fleet as
  compose services, built in-container and pinned like the rest. No host
  toolchain requirement remains.

### Tier 2, OS-bound live servers on hosted runners (change-triggered)

UltraVNC only runs on Windows; Apple Screen Sharing/ARD only on macOS.
Windows *containers* don't solve this: they exist
(`mcr.microsoft.com/windows/servercore` etc.) but are GUI-less (there is
no desktop session for a VNC server to share, so a screen-sharing server
has nothing to serve), and they only run on Windows hosts anyway (no help
for local dev on Linux/macOS, and no such thing as a macOS container at
all). So these two stay on full GitHub-hosted `windows-latest` /
`macos-latest` VMs, which are free for public repositories, but they are
only spun up when something relevant changes.

**QEMU/KVM joins this tier too, but for a different reason.** It's not a
necessity: a container with `--device /dev/kvm` passed through works fine,
and that's exactly what Tier 1's `qemu` service is for local dev. It's here
by choice: GitHub-hosted `ubuntu-latest` runners have had `/dev/kvm` since
2023 (enabled for the Android emulator action's nested virtualization), so a
raw `qemu-system-x86_64 -enable-kvm -vnc :0` on the bare runner (no
container, no guest OS even; the BIOS/firmware framebuffer alone is enough
to exercise QEMU's own RFB server) matches how real users actually meet
this server (a cloud provider's VM console, `virt-manager`, a bare `qemu`
invocation) more closely than a Dockerized one would. Same rationale as
Windows/macOS being untouched by a Python display driver: the server under
test should look like what a user's server actually looks like. It runs on
`ubuntu-latest` rather than `windows-latest`/`macos-latest`, so it's cheaper
than the other two Tier 2 jobs, but it follows the same change-triggered
trigger policy and setup/diagnostics script pattern below.

For all three jobs, each is only spun up when something relevant changes:

- The workflow triggers on `pull_request`/`push` **path-filtered to code
  that can affect server compatibility** (`vncdotool/**`, the workflow
  itself, server setup scripts) plus `workflow_dispatch` for on-demand
  runs. No scheduled runs: doc- and test-only changes never start an OS
  VM, and a quiet repository consumes nothing.
- Accepted trade-off: drift in the runner images or the packaged server
  (Chocolatey, apt) surfaces on the next change-triggered run rather than
  the night it happens, and blocks the PR that triggered it like any other
  CI failure.
- Each successful run can upload a wire capture as an artifact for
  offline debugging.

### Tier 3, Capture-only servers (community-sourced evidence)

RealVNC (Raspberry Pi OS), VMware/ESXi consoles, Proxmox, MobaXterm, and
anything else licensing or hardware puts out of CI's reach are covered by
community-recorded captures. But per the guiding principle, Tier 3 is
the tier of **last resort**: membership means "a way to run this server
live has not yet been found," and each Tier 3 server carries a note on
what its promotion path would be (emulation, a licensing change, a
self-hosted runner). Until promoted, the supply chain for these is the
community, so contributing a capture must be a paved road (detailed in
[testing-framework.md](testing-framework.md)):

1. **Record**: `vnclog --capture-raw` sits between the reporter's client
   (or a `vncdo` script) and their server and writes an archive
   (`docs/capture.md` says what is in it). The proxy removes secrets by
   construction rather than trusting them to manual editing.
2. **Submit**: attach the capture to a "compatibility bug" or "server
   report" issue. Captures are issue-thread evidence, not repo fixtures.
3. **Distill**: a maintainer replays the capture at the real client with
   the in-repo replay tool (`vncdo-replay`), finds the
   bug, and lands a byte-level unit test; that test, not the capture,
   is the permanent regression guard.

Golden bytes for decoder unit tests follow the same discipline at Tier 1:
per-encoding FBU fixture bytes are captured once against a pinned fleet
container, committed inline in the unit suite, and regenerated only via
reviewable PR diffs.

### Staying current: pins, drift, and ownership

- **Where the pins live**: the fleet's pins are in `tests/servers/Dockerfile`
  (the Debian base image, `aerokube/selenoid`'s tag, build arguments such
  as `LIBVNCSERVER_VERSION`); the compose file names images by
  `fleet-tag.sh`'s tag rather than a digest. The Windows servers come from
  Chocolatey unpinned, except TigerVNC, whose `setup.ps1` defaults a
  version that `TIGERVNC_VERSION` overrides.
- **Pinned on PRs, latest on schedule**: PR CI always runs the pinned
  fleet. A weekly scheduled job (Tier 1 containers only, cheap ubuntu
  minutes; OS runners are exercised solely by change-triggered runs and
  manual dispatch) re-runs the matrix against `:latest` images / newest
  packages and *files an issue* on failure instead of breaking PRs, so
  upstream drift becomes a tracked task, not a fire.
- Version-bump PRs (Dependabot/Renovate on image digests, or the weekly
  job's issue) regenerate any decoder golden bytes sourced from that
  server in the same PR, so pins and fixtures always move together.
- Ownership is explicit per tier: Tier 1 is maintainable by anyone with
  Docker; Tier 2 needs no hardware, only workflow upkeep; Tier 3 is
  honestly documented as "this access is not owned" and lives or dies by
  the recording pipeline, which is why the preceding paved road matters.

### Spike results (Tier 1 / Tier 2 viability)

**Tier 1: VIABLE.** Branch `claude/spike-server-fleet` (commit
`bbfd188`) holds a working proof: three in-repo Dockerfile-based services
(`tigervnc` no-auth, `tigervnc-auth` VNC-password, `x11vnc` over Xvfb)
defined in `tests/servers/docker-compose.yml` with `nc`-based
healthchecks, `make servers-up`/`servers-down`/`test-servers` wrappers, and
a parameterized `tests/functional/test_server_compat_docker.py` that connects, types,
and captures against each server. GitHub Actions run
[31729730724](https://github.com/sibson/vncdotool/actions/runs/31729730724)
is green end-to-end: image builds + healthcheck-gated `up --wait` in
~39 s, all three per-server tests pass, non-black screenshots uploaded as
artifacts, clean teardown, ~70 s total, no flakiness observed. Local
verification ran the identical test module against natively started
servers on the same ports (3/3 pass; the dev sandbox's egress policy
blocks registry pulls, a sandbox limitation, not a design one: the
maintainer's machine with normal Docker Hub access runs the compose path
directly).

Findings worth keeping:
- `api.connect()` leaves the Twisted reactor thread running until
  `api.shutdown()`: without it, test processes and CI steps hang forever
  after passing. Any harness built on the API needs a
  `tearDownModule`-style shutdown. (Also more evidence for the Phase 1
  "hangs instead of errors" theme.)
- Debian/Ubuntu split TigerVNC packaging: `vncpasswd` lives in
  `tigervnc-tools`, needed alongside `tigervnc-standalone-server`.
- Images stay small and layer-cached (~15–20 s builds); healthchecks make
  `up --wait` a reliable barrier.

**Graduated:** this spike's workflow has been folded into the `servers` job
in `.github/workflows/ci.yml` (PR-blocking, runs on every `pull_request` and
`push` to `main`); `spike-servers.yml` is deleted.

Tier 1 follow-ups:
- **Publish the screenshot gallery to GitHub Pages.** Captures currently
  reach the web only as a zipped artifact: the job summary carries a
  server/port/resolution table, but seeing the pixels means download →
  unzip → open `index.html`. Actions has no inline preview for artifact
  contents, and inlining the PNGs as `data:` URIs doesn't help: the
  markdown sanitizer strips them. Deploying the generated gallery to
  Pages gives a stable URL to link from the job summary (and outlives
  artifact expiry, which matters once fixtures reference these images).
  Needs Pages enabled on the repo, plus a decision on whether runs
  overwrite one `latest/` gallery or are namespaced by run ID. Interim
  option if Pages is unwanted: push captures to an orphan branch and have
  the workflow post/update a PR comment with `raw.githubusercontent.com`
  image links, so they render inline where review happens.
- **Image build tax: done.** The `servers` job in `ci.yml` pulls the fleet
  from GHCR, tagged by `tests/servers/fleet-tag.sh`, instead of
  rebuilding it. A miss falls back to building, so a PR that edits the
  fleet (and any fork PR) behaves as it did before the registry existed.
  The suite runs as three matrix shards (`FUNCTIONAL_SHARD=i/3`), each
  with its own fleet, so on a miss each shard builds. A `main` push whose
  tag is missing from the registry rebuilds and publishes it in
  `publish-fleet`, which waits on every shard. Publishing stays in this
  workflow because a separate workflow raced it: on the one push where
  the tag was new, both started together and CI pulled a tag its
  publisher had not yet written, so the change that introduced an image
  always paid for a build. The packages have to be public for the
  anonymous pull to work; a private package fails the pull and silently
  costs a build every run. A tag also maps to one set of apt packages
  forever, so Debian updates only arrive when that tree changes.

  Not `type=gha` layer caching: it was measured on this fleet and every
  configuration came out slower than the plain `docker compose --build`
  it replaced (68–106 s against ~50 s). Two costs sink it. `docker buildx`
  needs the `docker-container` driver to export cache at all, and pulling
  `moby/buildkit` to get one costs 6–11 s a run that plain compose never
  pays; and `--load` then has to copy five finished images back out of
  that container into the daemon. Restore never made that back: with
  correct per-target `scope=` the manifests import, but the expensive
  layers still rebuild, so all five `apt-get install`s and the
  libvncserver compile re-ran on every warm run. GHCR wins even against
  a cache that worked perfectly: pulling skips the build *and* the
  builder setup.
- Pin base images by digest.
- Deepen what the per-server scenario actually asserts (see Phase 0).

**Tier 2: VIABLE on both OSes**, proven on branch
`claude/spike-os-servers` (commit `2de3252`, workflow
`spike-os-servers.yml`); final run
[31730610001](https://github.com/sibson/vncdotool/actions/runs/31730610001)
has both jobs green after four evidence-driven rounds. The setup half of
the recipe below now lives in `.github/actions/os-server`, where each
script refuses to run outside a GitHub-hosted runner; the diagnostics half
stays as checked-in
scripts under `tests/servers/ultravnc/` and `tests/servers/screen-sharing/`
(each with a README recording why it does what it does), driven by
`tests/functional/test_server_compat_native.py`, which reuses the same server
description, round trip and screenshot gallery as Tier 1 via
`tests/functional/utils.py`.

*Windows / UltraVNC: works, full recipe:*
- `choco install ultravnc`; the install and service-config paths, and why
  not to search for them, are in `tests/servers/ultravnc/README.md`.
- UltraVNC refuses all connections until a password is set, regardless of
  `AuthRequired`: there is no no-auth shortcut. The `ultravnc.ini`
  `passwd=` hex uses the classic VNC password-*file* obfuscation (DES
  with the fixed `vncauth.c` key, bit-reversed), not the
  challenge-response transform, and is computable in a few lines of
  Python on the runner.
- Must run as a Windows service (`winvnc.exe -install` +
  `Start-Service`); `winvnc.exe -run` opens an interactive settings
  dialog instead of serving.
- `vncdo type` + `capture` succeed with genuine, non-black desktop
  content: Windows gives real visual assertions.

*macOS / Screen Sharing: works, full recipe:*
- Authenticate as the console owner, whose password is recovered from
  `/etc/kcpassword`. Connecting as any other account fast-user-switches into
  that account's first login, which sits at Setup Assistant.
- Grant `com.apple.screensharing.agent` ScreenCapture and PostEvent in the
  system TCC database; `kickstart` grants neither. Without them captures are
  one black colour and input never reaches the desktop.
- `kickstart -activate -configure -access -on -users … -privs -all -restart
  -agent`; Screen Sharing is socket-activated on port 5900.
- Auth is **ARD/Diffie-Hellman (type 30)** with username+password. The
  legacy VNC-password path does not work: kickstart accepts the flags but
  the server still demands ARD auth.
- Captures show the console owner's desktop on the runner's 1024x768
  display, and are asserted for content like the other servers'.
- Input sent in the ~2 s after Screen Sharing starts monitoring the screen
  for a connection is discarded inside ScreensharingAgent, with nothing on
  the wire to say when it ends (#593). Monitoring starts on the first
  FramebufferUpdateRequest, or on a SetEncodings preferring ZRLE, so
  a client that sees 003.889 in the handshake requests the screen at once
  and reports the connection made only after `--quirk-apple-input-wait`
  seconds (3 by default), so every session against it starts that much
  later, captures included. Fence is not
  supported: a ClientFence makes it drop all later input.
- Super, Alt and Hyper arrive as Command, and Meta as Option. Mode_switch
  and ISO_Level3_Shift do nothing. A character is turned into the key and
  modifiers that type it on the Mac's layout, and the held Option and Shift
  are replaced by those unless Command is down: Meta with `x` arrives as a
  bare `x`, while U+2248 (`≈`) arrives as Option-x with no modifier sent.
  Named keys such as the arrows keep Option and Shift. So
  `VNCDoToolClient._decodeKey` sends a Mac the character that Option and the
  key type on a US layout, the layout `--force-caps` also assumes. The dead
  keys `e`, `i`, `n` and `u` have no such character of their own: their
  accents arrive as the same key with Option and Shift. `§` arrives as the
  ISO section key rather than Option-6. An X11 dead key such as dead_acute
  does nothing, and a combining accent arrives as Option-a. Those
  combinations raise `UnsupportedKeyError`. Recorded by an AppKit window
  logging its key events, on the Intel runners for macOS 15 and 26. Hyper was
  recorded on 15 alone; Mode_switch, ISO_Level3_Shift, `§` and the spacing
  accents on 26 alone. Apple silicon was not measured.

*Graduation into Phase 0 proper:* both jobs run under the preceding
change-triggered policy as full type+capture checks with real screen
content.

**Graduated:** this spike's workflow now lives at
`.github/workflows/os-servers.yml` (renamed from `spike-os-servers.yml`),
change-triggered, path-filtered, and PR-blocking per the preceding policy.
Credentials come from `VNC_OS_SERVER_USERNAME`/`VNC_OS_SERVER_PASSWORD`
repository secrets, falling back to the spike values when unset.

**QEMU/KVM joined as a third leg, KVM-accelerated for real:** CI run
[32595062750](https://github.com/sibson/vncdotool/actions/runs/32595062750)
confirms `-accel kvm` (not a silent `tcg` fall back), `qemu-kvm: ready
after 1 attempt(s)`, and all four scenarios passing. The `os-server`
composite action calls `tests/servers/qemu-kvm/setup.sh` directly rather
than adding a `linux.sh` alongside `macos.sh`/`windows.ps1`, since the
script already does everything the action needs.

## Sequencing and effort

| Phase | Rough size | Depends on |
|---|---|---|
| 0, CI matrix + capture kit + decoder goldens | Medium; pure test/infra, no protocol risk | none |
| 1, Robustness/error reporting | Small–medium; touches negotiation paths | 0 (to verify against matrix) |
| 2, Tight, VeNCrypt, pixel formats | Large; the core protocol work | 0, 1 |
| 3, Desktop size, CU/Fence, WebSocket, clipboard | Medium, parallelizable per feature | 2 |
| 4, Docs, templates, diagnostics | Small, ongoing | 0 |

Phases 0 and 1 are deliberately front-loaded: they are cheap, carry no
protocol-breakage risk, and multiply the value of everything after them:
every Phase 2/3 feature lands with matrix coverage, and every future user
report arrives as an actionable error message plus, ideally, a capture.

## Issue map

| Issue | Addressed by |
|---|---|
| #90, #168, #275 | Phase 2.3 pixel formats |
| #138, #259 | Phase 2.2 VeNCrypt + Phase 3 WebSocket |
| #146, #262, #284, #322 | Phase 1 timeouts/errors (+ cut-text fix) |
| #167 | Phase 2.1/2.3 + command-line-tool flag |
| #201, #66, #273 | Phase 3 ContinuousUpdates/Fence |
| #264 | Phase 2.1 Tight + Phase 1 diagnostics |
| #269, #65 | Phase 3 keysym audit |
| #301 | Phase 3 ExtendedDesktopSize |
| #310 | Phase 2.2/2.5 VeNCrypt, RA2 spike |

## Risks

- **Proprietary auth (RA2)**: may prove infeasible; the fallback is
  first-class detection + documentation, which still removes the "silent
  failure" cost.
- **GUI servers in CI can be flaky**: mitigate with generous startup
  polling, per-server retry, and by quarantining unstable servers to a
  non-blocking change-triggered job rather than PR-blocking CI.
- **Decoder rewrites regress existing users**: the Phase 0 decoder
  golden unit tests (pixel-exact, per encoding) are the guard rail; land
  them first.
- **Upstream supply disappears**: a Chocolatey package or base image that
  is pinned can vanish or break. Mitigations: vendored in-repo Dockerfiles
  rather than third-party images, pins with the weekly drift job to catch
  breakage early, and distilled unit tests as the permanent floor: a
  server that loses live access degrades to Tier 3, not to zero coverage.
- **Tier 3 evidence goes stale**: a capture records one server version
  at one moment. `meta.json`'s version field makes staleness visible,
  and the paved capture road keeps the cost of a refreshed contribution
  low.
