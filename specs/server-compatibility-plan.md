# Server Compatibility

How vncdotool gets at the servers it claims to support, what those servers
were found to do that no specification says, and what is still open. The
README's Server Support section says which servers are supported and on what
evidence; [testing-framework.md](testing-framework.md) designs the tests that
run against them.

## Acquiring and maintaining server access

The compatibility matrix and the decoder goldens depend on one operational
question: how does vncdotool get and keep access to the servers it claims to
support? The answer is three tiers with different acquisition models, plus a
shared reproducibility discipline.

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
  OS (the canonical Tier 3 case) is a candidate for a live CI job
  via a QEMU-emulated Pi OS image on an ubuntu runner; if that works it
  leaves Tier 3 entirely.
- Where both exist, the live run is the source of truth for the
  compatibility matrix; captures serve discovery and as source material
  for unit-level decoder golden bytes, refreshed *from* live runs where
  possible rather than treated as an independent authority.

### Tier 1, Containerized Linux fleet (fully owned, fully reproducible)

TigerVNC, x11vnc, wayvnc, QEMU, LibVNCServer examples, KasmVNC and
Selenoid are all runnable on Linux, so vncdotool owns them
outright as a **Docker Compose fleet**. (QEMU here is a containerized
guest for local-dev convenience: Docker Desktop has no `/dev/kvm`, so it
runs TCG-only and boots slower; the CI-real, KVM-accelerated QEMU
coverage lives in Tier 2 below, run raw on the runner rather than in a
container.)

- One `tests/servers/docker-compose.yml` defines a service per
  server × configuration (`tigervnc`, `tigervnc-auth`, `tigervnc-vencrypt`,
  `x11vnc`, `qemu`, …), each on a distinct localhost port. Each is a target
  of the in-repo `tests/servers/Dockerfile`, which pins the base image and
  any source tarball: a vendored Dockerfile is preferred over third-party
  desktop images that aren't under vncdotool's control.
- `make servers-up` and `make servers-down` wrap compose so contributors
  never need to learn the fleet's internals; the same compose file is what
  the CI matrix jobs run. **Local dev and CI use identical bytes.**
- LibVNCServer's example servers, and `vncev`, the event sink, are built
  in-container like the rest, so the fleet needs no host toolchain.
- A websockify or noVNC bridge is not a target: it fronts one of these
  servers with a transport vncdotool already exercises against servers that
  speak it themselves, and a `vncdo` user dials the server rather than the
  bridge.

**Images are pulled from GHCR rather than built.** The `servers` job in
`ci.yml` pulls the fleet from GHCR, tagged by `tests/servers/fleet-tag.sh`,
instead of rebuilding it. A miss falls back to building, so a PR that edits the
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

### Tier 2, OS-bound live servers on hosted runners (change-triggered)

UltraVNC, TightVNC and TigerVNC's Windows server only run on Windows; Apple
Screen Sharing/ARD only on macOS.
Windows *containers* don't solve this: they exist
(`mcr.microsoft.com/windows/servercore` etc.) but are GUI-less (there is
no desktop session for a VNC server to share, so a screen-sharing server
has nothing to serve), and they only run on Windows hosts anyway (no help
for local dev on Linux/macOS, and no such thing as a macOS container at
all). So these stay on full GitHub-hosted `windows-latest` /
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
  itself, server setup scripts, the functional suite) plus
  `workflow_dispatch` for on-demand runs. No scheduled runs: doc- and
  unit-test-only changes never start an OS VM, and a quiet repository consumes nothing.
- Accepted trade-off: drift in the runner images or the packaged server
  (Chocolatey, apt) surfaces on the next change-triggered run rather than
  the night it happens, and blocks the PR that triggered it like any other
  CI failure.
- Every run, green or not, uploads the cursor tests' captures and wire logs
  as an artifact; a failed one adds screenshots and the server's own logs.
- The Windows servers' password comes from the `VNC_OS_SERVER_PASSWORD`
  repository secret, falling back to a visible throwaway value. Screen
  Sharing takes the console owner's own username and password, read off the
  runner.

### Tier 3, Capture-only servers (community-sourced evidence)

RealVNC (Raspberry Pi OS), VMware/ESXi consoles, Proxmox, MobaXterm, and
anything else licensing or hardware puts out of CI's reach are covered by
community-recorded captures. But per the guiding principle, Tier 3 is
the tier of **last resort**: membership means "a way to run this server
live has not yet been found," and each Tier 3 server should have a
promotion path (emulation, a licensing change, a self-hosted runner). Until promoted, the supply chain for these is the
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
per-encoding fixture bytes are captured once against a pinned fleet
container, committed under `tests/unit/fixtures/goldens/`, and regenerated
only via reviewable PR diffs.

### Staying current: pins, drift, and ownership

- **Where the pins live**: the fleet's pins are in `tests/servers/Dockerfile`
  (the Debian base image, `aerokube/selenoid`'s tag, build arguments such
  as `LIBVNCSERVER_VERSION`); the compose file names images by
  `fleet-tag.sh`'s tag rather than a digest. The Windows servers come from
  Chocolatey unpinned, except TigerVNC, whose `setup.ps1` defaults a
  version that `TIGERVNC_VERSION` overrides.
- PR CI always runs the pinned fleet. A version bump regenerates any decoder
  golden sourced from that server in the same PR, so pins and fixtures move
  together.
- Ownership is explicit per tier: Tier 1 is maintainable by anyone with
  Docker; Tier 2 needs no hardware, only workflow upkeep; Tier 3 is
  honestly documented as "this access is not owned" and lives or dies by
  the recording pipeline, which is why the preceding paved road matters.

## What the servers do

`tests/servers/*/README.md` holds what each setup script has to get right;
[cursor.md](cursor.md) holds how each server treats the mouse pointer, and
[pixel-format.md](pixel-format.md) the format each announces.

**UltraVNC**

- UltraVNC refuses all connections until a password is set, regardless of
  `AuthRequired`: there is no no-auth shortcut. The `ultravnc.ini`
  `passwd=` hex uses the classic VNC password-*file* obfuscation (DES
  with the fixed `vncauth.c` key, bit-reversed), not the
  challenge-response transform, and is computable in a few lines of
  Python on the runner.
- Must run as a Windows service (`winvnc.exe -install` +
  `Start-Service`); `winvnc.exe -run` opens an interactive settings
  dialog instead of serving.
- `vncdo type` and `capture` succeed with genuine, non-black desktop
  content: Windows gives real visual assertions.

**macOS Screen Sharing**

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
  `keys.MacKeyboard` sends a Mac the character that Option and the
  key type on a US layout, the layout `--force-caps` also assumes. The dead
  keys `e`, `i`, `n` and `u` have no such character of their own: their
  accents arrive as the same key with Option and Shift. `§` arrives as the
  ISO section key rather than Option-6. An X11 dead key such as dead_acute
  does nothing, and a combining accent arrives as Option-a. Those
  combinations raise `UnsupportedKeyError`. Recorded by an AppKit window
  logging its key events, on the Intel runners for macOS 15 and 26. Hyper was
  recorded on 15 alone; Mode_switch, ISO_Level3_Shift, `§` and the spacing
  accents on 26 alone. Apple silicon was not measured.

**QEMU/KVM** runs KVM-accelerated on a hosted runner: CI run
[32595062750](https://github.com/sibson/vncdotool/actions/runs/32595062750)
confirms `-accel kvm`, not a silent `tcg` fall back.

**TigerVNC on Debian and Ubuntu** is split across packages: `vncpasswd` lives
in `tigervnc-tools`, needed alongside `tigervnc-standalone-server`.

**An Extended Clipboard server** sends a negative `ServerCutText` length. The
client offers no Extended Clipboard encoding, so none should; one that does
is read as an unsigned length past `MAX_MESSAGE_PAYLOAD` and ends the
connection with an error naming the size, rather than waiting for bytes that
never come.

## Open

**Servers and security types**

- **RealVNC RA2/RA2ne (5/6/13)** is unimplemented, so a server offering only
  those fails. It is partially reverse-engineered in other clients: spike it
  first, and if it is infeasible, detect it and print how to switch the
  server to "VNC password" mode. The server in #310 offers `(19, 129, 5)`,
  VeNCrypt alongside RA2, so picking 19 is enough there; the fleet's wayvnc
  proves the case.
- **UltraVNC MS-Logon II (113/116)**: documented, implemented in other open
  clients, moderate effort.
- **Proxmox (#138)**: VeNCrypt and the WebSocket transport may between them
  cover it. Nobody has run either against a real Proxmox host.
- **The Tight security type** and the unimplemented parts of the Tight
  encoding are in [tight-wire.md](tight-wire.md), section 11; color-mapped
  servers are in [pixel-format.md](pixel-format.md), Deferred.

**Protocol**

- **ContinuousUpdates**, and *initiating* Fence, for reliable
  synchronization and faster captures (#66, #201, #273). The client answers
  a server's fence; the encoding stays unoffered until a flag and a command
  give it a caller.
- **Extended Clipboard**, for non-Latin-1 text.
- **Keysym audit** against QEMU/KVM for symbol characters and layouts
  (#269, #65).

**Diagnosis**

- A `vncdo probe`-style command that connects, prints the server version
  string, offered security types and negotiated encodings, then exits: the
  first thing to ask any reporter to run.
- `server:<name>` issue labels, and an issue template that says how to record
  a `vnclog --capture-raw` archive.
- `PixelFormat.VALIDATE` is off, and no test turns it on.

**The fleet**

- **Drift detection.** Nothing runs the matrix against newer upstream
  versions. A weekly job over the Tier 1 containers, filing an issue on
  failure instead of breaking PRs, would turn upstream drift into a tracked
  task. Base images are named by tag; pinning them by digest goes with it.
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

## Risks

- **Proprietary auth (RA2)**: may prove infeasible; the fallback is
  first-class detection + documentation, which still removes the "silent
  failure" cost.
- **GUI servers in CI can be flaky**: mitigate with generous startup
  polling, per-server retry, and by quarantining unstable servers to a
  non-blocking change-triggered job rather than PR-blocking CI.
- **Upstream supply disappears**: a Chocolatey package or base image that
  is pinned can vanish or break. Mitigations: vendored in-repo Dockerfiles
  rather than third-party images, pinned versions, and distilled unit tests
  as the permanent floor: a server that loses live access degrades to Tier 3,
  not to zero coverage.
- **Tier 3 evidence goes stale**: a capture records one server version
  at one moment. `meta.json`'s version field makes staleness visible,
  and the paved capture road keeps the cost of a refreshed contribution
  low.
