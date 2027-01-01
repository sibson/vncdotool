# Server Compatibility

How vncdotool gets access to the servers it claims to support, what each one
was found to do differently, and what is still missing. `README.md` (Server
Support) lists which servers are supported and on what evidence;
`docs/vncdo.md` says which encodings and VeNCrypt subtypes are implemented;
[testing-framework.md](testing-framework.md) is how they are tested.

## Still missing

- **RealVNC RA2/RA2ne (5, 6, 13, 129)**: partially reverse-engineered in
  other clients, so spike it first. A server offering nothing else fails, naming
  the types it offered; its user has to switch it to a VNC password. The server
  in #310 also offered VeNCrypt, which is enough.
- **UltraVNC MS-Logon II (113, 116)**: documented, and implemented in other open
  clients.
- **Proxmox** (#138): VeNCrypt and WebSocket are both implemented, but nobody
  has run either against a real Proxmox host. A `ws://` or `wss://` address
  records no hostname for VeNCrypt, so an X509 subtype over one is refused
  without `--tls-insecure-skip-verify`.
- **ContinuousUpdates**, and *initiating* Fence, for synchronization and faster
  captures (#66, #201, #273). The client answers a server's fence but does not
  offer the encoding until a command has a use for it.
- **Extended Clipboard**, for text outside Latin-1. vncdotool does not offer it,
  and a server that sends its negative length anyway is refused as an oversized
  payload.
- **Symbol characters and keyboard layouts against QEMU/KVM** (#269, #65).
- **Captures from servers that ignore `SetPixelFormat`** (#275).
- **A diagnostic command** that connects, prints the server's version, the
  security types it offers and the encodings it uses, then exits: the first thing
  to ask a reporter to run.
- **`server:<name>` issue labels, and an issue template** asking for the server's
  product and version and a `vnclog --capture-raw` archive.

Not a fleet target: a websockify or noVNC bridge. It fronts one of these servers
with a transport vncdotool already exercises against servers that speak it
themselves, and a `vncdo` user dials the server rather than the bridge.

## Acquiring and maintaining server access

Servers come in three tiers, by how vncdotool gets to run them.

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
- Where both exist, the live run is the source of truth.

### Tier 1, Containerized Linux fleet (fully owned, fully reproducible)

TigerVNC, x11vnc, wayvnc, QEMU, LibVNCServer examples, KasmVNC and Selenoid
are all runnable on Linux, so vncdotool owns them outright as a **Docker
Compose fleet**. (QEMU here runs TCG-only, since Docker Desktop has no
`/dev/kvm`; KVM-accelerated QEMU is in Tier 2 below.)

- One `tests/servers/docker-compose.yml` defines a service per
  server × configuration (`tigervnc`, `tigervnc-auth`, `tigervnc-vencrypt`,
  `x11vnc`, `qemu`, …), each on a distinct localhost port. One in-repo
  `tests/servers/Dockerfile` builds them all, a stage per server: that is
  preferred over third-party desktop images that aren't under vncdotool's
  control.
- `make servers-up` and `make servers-down` wrap compose, and CI runs the
  same compose file.
- LibVNCServer's example servers, and `vncev`, the event-sink verifier, are
  compiled in-container, so a contributor needs no toolchain.

### Tier 2, OS-bound live servers on hosted runners (change-triggered)

UltraVNC only runs on Windows; Apple Screen Sharing/ARD only on macOS.
Windows *containers* don't solve this: they exist
(`mcr.microsoft.com/windows/servercore` etc.) but are GUI-less (there is
no desktop session for a VNC server to share, so a screen-sharing server
has nothing to serve), and they only run on Windows hosts anyway (no help
for local dev on Linux/macOS, and no such thing as a macOS container at
all). So these two stay on full GitHub-hosted `windows-latest` /
`macos-26-intel` VMs, which are free for public repositories, but they are
only spun up when something relevant changes.

**QEMU/KVM joins this tier too, but for a different reason.** It's not a
necessity: a container with `--device /dev/kvm` passed through works fine.
It's here by choice: GitHub-hosted `ubuntu-latest` runners have had `/dev/kvm` since
2023 (enabled for the Android emulator action's nested virtualization), so a
raw `qemu-system-x86_64 -enable-kvm -vnc :0` on the bare runner (no
container, no guest OS even; the BIOS/firmware framebuffer alone is enough
to exercise QEMU's own RFB server) matches how real users actually meet
this server (a cloud provider's VM console, `virt-manager`, a bare `qemu`
invocation) more closely than a Dockerized one would. Same rationale as
Windows/macOS being untouched by a Python display driver: the server under
test should look like what a user's server actually looks like. It runs on
`ubuntu-latest` rather than `windows-latest`/`macos-26-intel`, so it's cheaper
than the other two Tier 2 jobs, but it follows the same trigger policy.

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

### Tier 3, Capture-only servers (community-sourced evidence)

RealVNC (Raspberry Pi OS), VMware/ESXi consoles, Proxmox, MobaXterm, and
anything else licensing or hardware puts out of CI's reach are covered by
community-recorded captures. Tier 3 is the tier of **last resort**:
membership means "a way to run this server live has not yet been found."
Contributing a capture has to be easy, since the community is the only
source of them:

1. **Record**: `vnclog --capture-raw` sits between the reporter's client
   (or a `vncdo` script) and their server and writes an archive
   (`docs/capture.md` says what is in it). The proxy removes secrets by
   construction rather than trusting them to manual editing.
2. **Submit**: attach the capture to a GitHub issue. Captures are
   issue-thread evidence, not repo fixtures.
3. **Distill**: a maintainer replays the capture at the real client with
   the in-repo replay tool (`vncdo-replay`), finds the
   bug, and lands a byte-level unit test; that test, not the capture,
   is the permanent regression guard.

Decoder goldens come from the Tier 1 fleet instead; see
[decoder-goldens.md](decoder-goldens.md).

### Staying current: pins, drift, and ownership

- **Where the pins live**: the fleet's pins are in `tests/servers/Dockerfile`
  (the Debian base image, `aerokube/selenoid`'s tag, build arguments such
  as `LIBVNCSERVER_VERSION`); the compose file names images by
  `fleet-tag.sh`'s tag rather than a digest. The Windows servers come from
  Chocolatey unpinned, except TigerVNC, whose `setup.ps1` defaults a
  version that `TIGERVNC_VERSION` overrides.
- **Nothing bumps them.** Dependabot covers only the Python dependencies,
  and no scheduled job runs the fleet against newer servers, so a version
  moves when someone edits the Dockerfile. A bump regenerates any decoder
  golden sourced from that server in the same pull request. Still open: a
  weekly Tier 1 run against the newest versions that files an issue on failure
  rather than breaking pull requests, and pinning the base images by digest.
- **A pin can vanish upstream**, a Chocolatey package or a base image alike.
  Unit tests distilled from a server outlive access to it.

### Images in CI

The `servers` job in `ci.yml` pulls the fleet from GHCR, tagged by
`tests/servers/fleet-tag.sh`, instead of rebuilding it. A miss, as on a PR
that edits the fleet, falls back to building.
A `main` push whose tag is missing from the registry rebuilds and publishes it
in `publish-fleet`, which waits on the suite. Publishing stays in this
workflow because a separate one would race it: on a push with a new tag
both start together, and CI pulls a tag its publisher has not yet
written. The packages have to be public for the anonymous pull to work; a private package fails the pull and silently
costs a build every run. A tag also maps to one set of apt packages
forever, so Debian updates only arrive when that tree changes.

Unpacking the base layer, which every image shares, is most of the pull.
Three things keep the fetch short:

- `publish-fleet` compresses layers with zstd. `docker compose push` only
  writes gzip, so it builds and pushes with `docker buildx bake`. Bake
  resolves the build contexts against the current directory rather than the
  compose file, so it runs in `tests/servers`.
- The `base` stage deletes LLVM, Z3 and Mesa's drivers in the `RUN` that
  installs them. `x11-utils` and the X servers depend on them through
  `libgl1`, but no server in the fleet renders with OpenGL. With
  zstd, that takes the whole fleet from 213 MB compressed to 146 MB.
- The health checks set `--start-interval`, which needs Docker Engine 25 or
  newer. At the default, the first check runs after 5 s, and `up --wait`
  waits for it.

Rejected: `type=gha` layer caching. Measured on this fleet, every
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

Captures reach the web only as a zipped artifact. Publishing the
screenshot gallery to GitHub Pages would give the job summary a stable URL to
link; it needs Pages enabled on the repository and a decision on whether runs
overwrite one gallery. Inlining the PNGs as `data:` URIs does not work: the
markdown sanitizer strips them. Without Pages, captures pushed to an orphan
branch would render in a pull request comment through
`raw.githubusercontent.com` links.

## What the OS-hosted servers do

The setup each one needs is in its own README: `tests/servers/ultravnc/`,
`tests/servers/tightvnc/`, `tests/servers/tigervnc-win/`,
`tests/servers/screen-sharing/` and `tests/servers/qemu-kvm/`.

macOS Screen Sharing differs from the others:

- About 2 in 100 connections log in and then get no ServerInit until another
  client connects. The ClientInit sits unread: `screensharingd` appears to wake
  its main loop before it registers the socket. So when a server that announced
  003.889 stays silent for `screensharing.WAKE_SECONDS` after the login, the client opens
  and closes a second TCP connection to it. Through a WebSocket proxy or a Unix
  socket that connection does not reach the Mac.
- Input sent in the ~2 s after Screen Sharing starts monitoring the screen
  for a connection is discarded inside ScreensharingAgent, with nothing on
  the wire to say when it ends (#593). Monitoring starts on the first
  FramebufferUpdateRequest, or on a SetEncodings preferring ZRLE, so
  a client that sees 003.889 in the handshake requests the screen at once
  and reports the connection made only after `--quirk-apple-input-wait`
  seconds (3 by default), so every session against it starts that much
  later, captures included. Fence is not
  supported: a ClientFence makes it drop all later input. A second connection
  that does not log in leaves the discarding as long as it was, so the
  wake-up above is no cure for it.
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

The server in Apple's Virtualization framework (`_VZVNCServer`, which
`tart run --vnc-experimental` starts) is not in CI. Measured with a Linux guest
on the Intel runners for macOS 15 and 26; a macOS guest was not measured:

- After the first frame it leaves every FramebufferUpdateRequest, incremental
  or not, unanswered until the screen changes (#708), then answers a
  non-incremental one with the whole area, whether the change came before or
  after the request. Sending SetEncodings or SetPixelFormat again, moving the
  pointer or asking for another area draws no answer. So when a server named
  `Virtualization` stays silent for `VNCDoToolClient.UNCHANGED_AFTER`, a full
  refresh ends with the screen already held, which matched what a new
  connection was sent. Each capture of a still screen therefore takes two
  seconds. Other servers are waited for, since silence from them may mean they
  are slow.
- Silence also covers the time it takes to compress a frame, as it sends
  nothing until that is done. With ZRLE, the one of our default encodings it
  uses, random noise took 0.08 s at 1024x768, which scales to 0.9 s at 4K.
- A client that does not offer DesktopSize crashes it, and the virtual machine
  with it.
