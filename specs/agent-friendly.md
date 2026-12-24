# Agent-Friendly vncdotool

What makes an AI agent that has to see and drive another machine -- a VM, a
remote desktop, a device with a VNC server -- reach for vncdotool first, and
keep using it once it has: the decisions, what was rejected, and the survey
they rest on. Items 1 to 7 are built, 8 is rejected.

An agent doing computer use runs a loop: look at the screen, decide, act,
look again. Every turn costs a model call, so the plumbing underneath has to
be cheap per step, honest about what is on the screen, and exact about where
the pointer lands. Once the agent has worked a flow out, repeating it through
the model again is the expensive way to do it; a script replays it for
nothing, deterministically, in CI.

## Decisions

| # | Item | Decision |
|---|---|---|
| 1a | Positioning copy: PyPI description/keywords, README, docs index | accepted |
| 1b | `vncdo --help` epilogue and `llms.txt` | accepted |
| 2 | Non-interactive safety | accepted (#565, #566) |
| 3 | Pointer and input ergonomics | accepted (#567 for `type`); `--auth` not built |
| 4 | MCP server | accepted: `vncdotool[mcp]` extra and registry publishing approved; no screenshot unless asked, `stable` 0.5 s before one, no batch call in v1 |
| 5 | Scaled screenshots with coordinate mapping | revised: `--scale-down auto\|WxH\|N`, whole scale factors only, replacing `--max-size`; a session is native or scaled throughout |
| 6 | Agent-written scripts | revised: no recording; the agent writes the `.vdo` as it goes, with a `scale-down` line; `-C`/`--workdir` for paths |
| 7 | `--json` | accepted; shape in 7, `capture -` rejected |
| 8 | Skill and plugin | rejected: `llms.txt` carries the same contract |

## How agents find a tool

Four channels, in the order an agent meets them:

1. **Tools already wired into the harness.** An MCP server the user has
   configured is offered to the model as typed tools on every turn. This is
   the strongest position there is: the model does not choose vncdotool, it
   is handed it. Python MCP servers are conventionally launched with `uvx`,
   so a PyPI-published server needs no install step.
2. **Skills and plugins**, matched against the task by description. Item 8
   says why vncdotool ships none.
3. **The shell.** An agent with a terminal that already knows vncdotool's
   name runs `vncdo --help` and reads it as its whole manual.
4. **The web and the model's training data**: the README, the PyPI page, the
   docs site, and `llms.txt`, the conventional index that makes a docs site
   legible to a model.

What would make vncdotool win, as against the alternatives below: it is the
only one of them tested against real servers across encodings and security
types, and the only one with deterministic replay as a first-class outcome.
Both are invisible unless the description says so.

## Prior art

Surveyed 2026-12-10; star counts and push dates from GitHub at that date.

**VNC MCP servers**, none wrapping vncdotool:

| Project | Lang / library | Notes |
|---|---|---|
| [hrrrsn/mcp-vnc](https://github.com/hrrrsn/mcp-vnc) | TS, `@computernewb/nodejs-rfb` | most-starred pure VNC MCP (63); screenshot, click, move, key, type |
| [mcvnc](https://pypi.org/project/mcvnc/) | Python FastMCP, asyncvnc2 (GPL-3) | multi-session, wait-for-change, clipboard, region screenshots |
| [oriel-vnc](https://pypi.org/project/oriel-vnc/) | Python, uvx | the only VNC server in the official MCP registry; scaled `vnc_screenshot` plus `vnc_zoom` at full resolution |
| [regulad/vnc-mcp](https://github.com/regulad/vnc-mcp) | Python, pyvnc fork (AGPL-3) | tested against krfb |
| [volkan-m/vnc-mcp-server](https://github.com/volkan-m/vnc-mcp-server) | TS, rfb2 | grid overlay, Tesseract OCR |
| [baryhuang/mcp-remote-macos-use](https://github.com/baryhuang/mcp-remote-macos-use) | Python, own RFB | 493 stars, stale since 2025-06; macOS Screen Sharing only |
| [ARAS-Workspace/claude-kvm](https://github.com/ARAS-Workspace/claude-kvm) | Swift daemon (GPL-3) | Apple Silicon only; batched action queue, diff/baseline, OCR |

Each tests against one or two servers, if any; none claims a compatibility
matrix, deterministic replay, or exact (lossless, pointer-free) captures.
That is the gap vncdotool fills, and the description has to say so.

**Reference agents** mostly do not use VNC to act.
[Anthropic's computer-use demo](https://github.com/anthropics/claude-quickstarts/tree/main/computer-use-demo)
drives X11 with `xdotool` and runs x11vnc/noVNC only for a human to watch;
it recommends XGA and scaling coordinates back. Anthropic's
[computer tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)
defines screenshot, zoom, left/right/middle/double/triple click,
left_click_drag, mouse_move, left_mouse_down/up, cursor_position, scroll,
type, key, hold_key and wait; its newest toolset makes each a separate tool,
earlier ones a single `computer` tool with an `action` field. OpenAI's
[computer tool](https://developers.openai.com/api/docs/guides/tools-computer-use)
has the same vocabulary and batches several actions per call.
[ScreenAgent](https://github.com/niuzaisheng/ScreenAgent) is VNC-native,
with a side clipboard service for Unicode text. A VNC client is what lets
any of these act on a machine they cannot install `xdotool` on -- a Windows
or macOS VM, a device, a hypervisor console.

**Screenshot size.** Vendor limits, and the box chosen from them, are under
item 5.

**Discovery.** No single catalog is the source of truth for clients. The
official MCP registry (`registry.modelcontextprotocol.io`, run by the MCP
project, still in preview as of 2026-12-10) calls itself "a primary source
of truth that sub-registries can build upon" and says it "is not intended
to be directly consumed by host applications": downstream marketplaces
poll it and clients read those. No client documents which registry it
reads. GitHub's `github.com/mcp`, where VS Code's MCP page points, uses
the official registry's naming scheme but does not say it reads it.
Claude's connector directory and Claude Code's plugin marketplaces do
not mention it; each has its own submission process. glama.ai, smithery,
mcp.so and PulseMCP are separate directories with undocumented sources.
Publishing to the official registry is therefore the upstream step, not
the whole of discovery. It holds metadata only; a PyPI server
is listed via `server.json` (name `io.github.<user>/<name>`, description of
at most 100 characters, `packages[]` with `registryType: pypi`) and proves
ownership with an `mcp-name:` line in the README PyPI renders. Claude Code
plugins install from a marketplace repo carrying
`.claude-plugin/marketplace.json`. [llms.txt](https://llmstxt.org/) is a markdown file at the
site root: an H1, an optional blockquote summary, then H2 sections of links.

## The items

### 1. Say what it is for

The PyPI summary and keywords, the README, `vncdo --help` and `llms.txt` lead
with driving any machine that has a VNC server, honest screenshots, and
replaying what an agent worked out as a script in CI. `docs/index.md` is only
an include of the README's body, because two near copies had drifted.

### 2. Make the CLI safe for a non-interactive caller

`docs/vncdo.md` has the behaviour. The choices behind it:

- **Never prompt without a controlling terminal**, exit 3 instead. `getpass`
  reads `/dev/tty`, so the test is for a terminal, not `isatty(stdin)`: a
  script piped on stdin that prompts at the terminal keeps working.
- **`VNCDOTOOL_PASSWORD`** keeps the password out of `ps` and out of the
  agent's transcript, where `-p` puts it.
- **`--timeout` bounds each blocking wait, with a default**, not the whole
  run. An agent cannot be relied on to pass `-t`: `llms.txt` reaches only
  agents that loaded it, and a harness killing a hung shell command leaves
  the agent a killed process instead of exit 40. A per-wait bound fails where
  the hang is, and never fails a long run that is making progress, which a
  replayed script (6) is by design.
- **`stable` and `rstable` are bounded at SECONDS plus the timeout**, since
  their minimum runtime is SECONDS: under the 60 s default, `stable 90` would
  otherwise always fail.
- Rejected: a new `--wait` flag for the bound. "wait" already names an action
  (`stable`, `pause`, the computer tools' `wait`).

### 3. Pointer and input ergonomics

`docs/commands.md` has the commands. Each `vncdo` call is a new connection,
so a `click` issued in a later invocation than its `move` cannot rely on
where that one left the pointer.

- `click`, `dclick`, `mousedown`, `mouseup` and `scroll` take an optional
  position, so one command is one self-contained action.
- `scroll`'s N defaults to 1, one notch, so the command says exactly what it
  sends; the MCP tool's `amount=3` is that layer's default. One number is N,
  two are X Y, three are N X Y.
- Key repeat and the pacing of a drag are in
  [key-repeat-and-drag.md](key-repeat-and-drag.md).
- `type` sends `enter` for a newline, and the X11 Unicode keysym above
  U+00FF, where rfbproto defers to the X Window System. Which servers honour
  those keysyms was measured, since it is exactly the kind of thing that
  works on one server and no other. `pastefile` remains the fallback for a
  large Latin-1 text.
- **Not built: an auth-type choice** (`--auth vnc,none,...`) restricting what
  the client offers, which now takes overwriting `RFBClient.SUPPORTED_AUTHS`.
  It was for a server on which ARD outranks a VNC password that would work
  (#568, closed without a report; `tests/servers/screen-sharing/README.md`
  says current macOS demands ARD anyway). It changes the wire, so check
  rfbproto's security-type sections before designing it.

### 4. An MCP server, as an optional extra

This is the persistent session, the screenshot-returning action, and the
discovery channel in one piece, so it carries most of the value.

**Shape.** In-repo module `vncdotool/mcp.py`, behind an optional extra
`vncdotool[mcp]` (depends on the official `mcp` Python SDK, which brings
pydantic, anyio, httpx, starlette and uvicorn), with a console script
`vncdo-mcp`. Launched as `uvx --from 'vncdotool[mcp]' vncdo-mcp -s HOST`.

- In-repo rather than a separate package because the server is thin over
  `api.connect()` and must move with the client: a separate package pins a
  version range and drifts. It also inherits the fleet: the functional suite
  can drive `vncdo-mcp` over stdio exactly as it drives `vncdo` over
  `subprocess.run`, so its failures are contained the same way.
- An extra rather than a core dependency because the SDK's tree is larger
  than vncdotool's own, and nobody using `vncdo` in CI should pay for it.
- Rejected: a separate `vncdotool-mcp` package. Its only advantage is
  release independence, which matters little for a server this thin.

**Threading.** The SDK runs handlers on an asyncio loop. `docs/library.md`
supports exactly one application thread per client, with the reactor on its
own daemon thread. Two ways to honour that:

- *Chosen:* one dedicated worker thread (`ThreadPoolExecutor(max_workers=1)`)
  owns the `api.connect()` proxy; every tool handler awaits
  `loop.run_in_executor(worker, ...)`. All calls are serialised, which a
  single screen wants anyway, and it is the tested `api.py` path, including
  the per-call result queue of #553.
- *Rejected for v1:* installing Twisted's `asyncioreactor` on the SDK's loop
  and awaiting Deferreds with `Deferred.asFuture`. No threads, but every
  vncdotool module imports `twisted.internet.reactor` at import time, so the
  install order becomes load-bearing, and `api.py`'s thread would have to be
  bypassed entirely. Worth a spike only if the executor hop measurably costs.

Never `api.shutdown()` until the process exits; a reactor cannot restart.

**Transport: stdio only.** The client that starts the process is the only
one that can drive the machine.

- Rejected for v1: streamable HTTP. The SDK serves it with one call, but
  then anything that reaches the port types and clicks on the machine --
  any local process, and a browser page through DNS rebinding -- so it
  needs token or OAuth auth and Origin checks. What it buys (an agent in a
  container or on another host, a session outliving its client, clients
  sharing a screen and fighting over the pointer) is no use case yet.
- Rejected: a Unix socket. MCP defines stdio and streamable HTTP only, and
  clients start a command or open a URL, so a socket needs a bridge in
  front; a session outliving its client is HTTP's case too.

**Tools.** Names follow the action vocabulary Anthropic's and OpenAI's
computer tools share (screenshot, click, type, key, scroll, drag, wait), one
tool per action as Anthropic's newest toolset does, so an agent's prior
transfers. Where `vncdo` has a command for the same action the tool takes
its name, so an agent that moves between the two reuses one vocabulary:
`stable`, not `wait`, whose vendor meaning is a fixed sleep. `screenshot`
keeps the vendor name, since it returns the image where `capture` writes a
file. Beyond the client, this layer must track the pointer,
reconnect, scale, settle, and render to memory rather than a temp file
(`renderScreen()` already does). The tools, their arguments and what each
returns are in `docs/mcp.md`.

By default an acting tool returns at once, without a screenshot, leaving a
50 ms gap before the next action as `vncdo` leaves its `--delay`. Agents are
expected to batch, and a batch needs one picture, at its end; the server
cannot tell which calls shared a turn, so the agent asks for it with
`screenshot=true`. That waits for 0.5 s of quiet first. The `stable` argument
alone waits without taking a picture, for an action the next one depends on.
It is `vncdo`'s `stable`, not a fixed sleep: it waits for a quiet window, so a
slow repaint only takes longer; one that pauses mid-way for longer than the
window needs a larger value.

No batch call in v1. An agent batches by calling several tools in one turn,
which saves the round trips and keeps an error naming the action that failed.
Rejected for now: an `actions` array as in OpenAI's computer tool and
claude-kvm's queue; one result for several actions hides which went wrong.
It can be added later without breaking a caller.

**Configuration, not tool arguments, for the target.** Server address,
password and TLS options come from the launch command or `VNCDOTOOL_*`
variables, never from a tool call. A model should not choose which host to
open, and credentials in tool arguments land in transcripts. One server per
MCP process; a second machine is a second configured server.

**Errors.** A failed tool returns `isError` with the `--json` error object
of item 7, so the MCP surface and the CLI share one vocabulary. A lost
connection reconnects on the next call rather than leaving the process
dead.

- As built (`vncdotool/mcp.py`, `docs/mcp.md`): the SDK is pinned
  `mcp>=2.3,<3`, whose server class is `MCPServer` (1.x called it
  `FastMCP`). The connection is opened on the first tool call, not at
  startup, so a client that only lists tools never touches the server.
  Screenshots ask for a full refresh, bounded by `--timeout` on the
  reactor like every other wait. An incremental refresh is answered only
  once something changes, so on a still screen it never returns.
- The session drops its connection and reopens it on the next call in
  three cases. The first is a call that fails with `CONNECTION_FAILED`,
  `CONNECTION_LOST`, `AUTHENTICATION_FAILED` or `PROTOCOL_ERROR`. The
  second is `api.ProxyTimeoutError`: the proxy cancels the call, but a
  server that left it unanswered for the whole timeout is not trusted
  with the next one. The third is the server closing the connection,
  which the session checks for before it hands out the client. That check
  fails the next call with `CONNECTION_LOST` when nothing has shown that
  the last action arrived: a `move`, or one without a screenshot, and
  no screenshot since. The call after that one reconnects.
- Two things save model requests. Every tool sets Claude Code's
  `_meta["anthropic/alwaysLoad"]`, which loads it without a tool search.
  The server instructions tell the agent to send the actions it already
  knows in one turn. The server answers each of those calls alone and
  cannot tell which shared a turn, so it cannot skip the rest when one
  fails; the instructions warn the agent instead.
- A `stable` wait that times out is not a tool error: the action was sent, so
  the result says `"stable": false` rather than inviting a retry. The
  wait is bounded on the reactor (`stableScreen(timeout=)`), because the
  proxy queues each call behind the last and an unbounded watch on a busy
  screen would block every later one.
- No recording, per item 6: no `checkpoint` or `export_script` tool. An
  agent's coordinates are `vncdo`'s under the same `--scale-down`, so it
  writes the script's lines itself.
- The functional scenario (`tests/functional/test_mcp.py`) drives
  `vncdo-mcp` over stdio against every scene server at scale factor 2 and
  compares each screenshot with the scene's oracle shrunk by 2. It opens
  no second connection while the session is up: the fleet's KasmVNC
  refuses one, exiting 20, and drops the first. A second scenario moves
  the pointer on KasmVNC under `--dialect kasmvnc` and takes a
  screenshot, since a key-only scene passes there with no dialect at all.
- `publish.yml`'s `publish-to-mcp-registry` job publishes `server.json`
  from the repository root. Rejected: a `make release` step. The registry
  checks that the PyPI release it names exists, so the job runs
  after the PyPI upload the tag starts; a `make release` step would race
  that upload. The job stamps the tag's version into `server.json`. It
  runs a pinned `mcp-publisher` whose sigstore bundle is verified against
  the registry's release workflow. It logs in with GitHub OIDC, so no
  token is stored, and holds only `contents: read` and `id-token: write`.
- The registry entry launches `vncdo mcp`, not `vncdo-mcp`: `uvx --with
  vncdotool[mcp]==VERSION vncdotool@VERSION mcp --server HOST`. The
  registry schema has no field naming a command. VS Code builds a PyPI
  entry as `uvx <runtimeArguments> <identifier>@<version>
  <packageArguments>`, so the package's own `vncdotool` script is always
  the command, and the extra can only come in through `--with`.
  `publish.yml` stamps the version into the `--with` pin as well as the
  package's. `--from vncdotool[mcp]` with `vncdo-mcp` as a runtime
  argument, the form some registry entries use, does not start from VS
  Code: it appends `vncdotool@VERSION` after the script, and `vncdo-mcp`
  refuses the stray argument.

### 5. Screenshot scaling with coordinate mapping

Computer-use models are given screenshots within a fixed pixel budget and
answer in that image's coordinates. Vendor guidance is to downscale
client-side and scale the model's coordinates back up, and every reference
agent does this itself.

- Vendor-neutral: limits differ by vendor and by model generation, so
  vncdotool hard-codes no vendor's numbers into the CLI. Anthropic's
  computer-use page (checked 2026-12-10): earlier models take a 1568 px
  long edge and about 1.15 MP, scaled by
  `min(1, 1568/long_edge, sqrt(1.15e6/pixels))`; Claude 4.7 and later take
  a 2576 px long edge and 4784 visual tokens (28 px patches). The page
  says that covers "every model that supports
  `computer_toolset_20260801`", which it lists as Fable 5.2, Mythos 5.2,
  Opus 5.5, Sonnet 5.5 and Haiku 5.5. The API
  **rejects** an oversized computer-use screenshot rather than shrinking
  it, and the model answers in the screenshot's pixels. The same page
  recommends 1024x768 or 1280x720 for desktops, 1280x800 or 1366x768 for
  web apps, and nothing above 1920x1080.
- OpenAI's computer-use guides (checked 2026-12-10) prefer
  `detail: "original"` with no downscaling, and when scaling down report
  "strong performance with 1440 × 900 and 1600 × 900". Their API resizes
  oversized images itself, except past a 30,000-patch limit, which it
  rejects. Coordinates come back in the screenshot's space and must be
  mapped back if it was scaled.
- `--scale-down auto` is a 1920x1080 box, and the MCP server defaults to
  it, since an MCP server cannot tell which model is calling it.
  Most desktops then go unscaled, as OpenAI prefers; it is the ceiling
  Anthropic's page recommends; and it is inside every Claude 5.x model's
  limit (2691 visual tokens of 4784). It is over the pre-4.7 Claude limit,
  so a user on an older Claude sets `--scale-down 1280x800`. Rejected:
  1440x900 (OpenAI's best-observed downscale, 1716 tokens), which saves
  about a third of the tokens per screenshot but discards detail on the
  common 1920x1080 desktop with no evidence it clicks better; and
  1280x800, safe for every documented model, at more cost in detail.
- `--scale-down` (CLI, off by default) puts a session in one of two modes,
  **native** or **scaled**, for its whole length; `docs/vncdo.md`
  (`--scale-down`) gives its values and what they scale. There is
  no per-command choice: two capture commands, one for the model and one
  for references, were rejected, since every caller would have to know
  which to use when. Rejected spellings: `--scale 1/N`, awkward to type
  and read; and `--scale 2`, which reads as enlarging.
- Whole scale factors because the mapping is then exact: a scaled pixel is an
  N x N block of native pixels, a scaled point maps to native
  `x * N + N // 2`, the block's centre, and the pointer maps back to the
  same scaled point. An odd factor (3440x1440 fitted exactly into a box)
  rounds, so a point can map past the screen edge and the pointer drifts
  by one; the first build (`--max-size`, an exact fit) needed a clamp for
  it. The cost is a smaller image: 3440x1440 in 1280x800 becomes scale factor 3,
  1147x480, where an exact fit gives 1280x536.
- In scaled mode everything is in the scaled space, coordinates and
  pointer included, so an agent never converts. Captures are
  box-filtered, aspect kept. `--json`'s `desktop` keeps the native size
  beside the scale factor.
- A capture is stamped with its scale factor, and `expect` compares at the
  reference's scale factor whatever mode the session is in, so a
  reference taken under one scale factor is never silently compared at
  another.
- As built: a screen that N does not divide loses its last partial row
  and column of blocks (under N pixels) from a full capture, so every
  scaled pixel is a whole block and every scaled point lands on the
  screen. A `scale-down` line with no `--scale-down` mixes the scaled client in at
  that line, so the commands before it stay native.
- The scale factor is recomputed on a desktop resize. Client-side only: RFB has
  no portable server-side scaling (UltraVNC's SetScale is one server's).

### 6. Agent-written scripts

The agent explores once and
leaves a `.vdo` script that `vncdo` replays in CI with no model in the
loop.

The agent writes the script itself, as it goes. Every `vncdo` command it
runs is already a `.vdo` line, so once a step works it appends that line;
wrong turns, retries and look-only captures are never written, and the
script needs no pruning.

- Rejected: recording (`vncdo --record FILE`, and the MCP server feeding
  the same writer). This was the first design and was built on #588. An
  exploration is mostly false steps, so a recording is a draft someone
  must edit before it is worth replaying, while the agent already knows
  which steps mattered. Recording also needed its own `checkpoint`
  command to save native references from a scaled session, which a
  session that is scaled throughout does not need.
- A script written in scaled mode starts with a `scale-down` line repeating
  the agent's `--scale-down` value (`scale-down auto`, `scale-down 2`), so the file is
  self-describing and `vncdo test.vdo` replays it with no flag. A
  `--scale-down` on the command line that disagrees with the script's line is
  refused rather than applied twice. A different desktop size breaks
  coordinates whichever mode the script was written in; the scale factor stamp
  on each reference makes that fail loudly, naming both scale factors.
- A reference image is a `capture`: in scaled mode `vncdo --scale-down auto
  capture ok.png` then `expect ok.png` in the script. One that should
  stay native is `vncdo capture native.png`, unstamped, which `expect`
  compares natively even in a scaled script. No separate checkpoint
  command.
- Scaled coordinates convert to native exactly (`x * N + N // 2`), so a
  scaled script can always be rewritten as a native one; its stamped
  references stay scaled.
- `-C DIR` (`--workdir`) runs `vncdo` from an existing DIR, so a script
  and the references it names bare (`expect ok.png`) are read there:
  `vncdo -C outputs test.vdo`.
- Agent think-time is not a `pause`: the agent appends a `stable` after an
  action whose effect a later line depends on.
- Over MCP the server writes the lines (`docs/mcp.md`, Leaving a Script
  Behind). An agent never holds a screenshot's bytes, only the image, so
  the server saves a reference for it. Saving is off until `-C DIR` at
  launch: the server writes outside the client's own file permissions, so
  the launch command is where that write is granted.

### 7. `--json` for the CLI

One JSON object on stdout when the run ends, success or failure; its
fields are in `docs/vncdo.md` (`--json`). Its `error` is the
shape the MCP server's errors take (item 4), so an agent parses one format
whichever front end it uses. The exit status is unchanged; a separate
`status` string was dropped as a restatement of it.

- `captures[].width/height` are the sizes written, so an agent can map a
  coordinate back without opening the file.
- `vncdo` writes nothing to stdout but `pointer`'s answer (diagnostics go
  to stderr), so the object is the whole of stdout and needs no framing.
- It is opt-in, not switched on when stdout is not a terminal: a script
  piping `vncdo` must not start receiving JSON.
- An error argparse raises while parsing options (an unknown option, a
  non-number `--delay`) prints no object, since `--json` is not known yet.
- `type`'s text is replaced by its length in `command`: what an agent
  types is often a password, and the object lands in its transcript.

This is what lets a shell-only agent (no MCP) parse an outcome instead of
reading prose, and gives it the screen size without a capture.

Rejected: `capture -`, writing the PNG to stdout. An agent reads a file as
easily as a pipe, so `capture shot.png` then reading the file does the same
job, and a second stdout payload would have to be fenced off from `--json`.

### 8. A skill, and a plugin -- rejected

A `SKILL.md` teaching the CLI's contract, packaged as a Claude Code plugin
with the MCP config from 4. Rejected: the contract -- a position on every
pointer action, `VNCDOTOOL_PASSWORD`, the exit-status groups, `--json`,
`--scale-down`, writing the `.vdo` as it goes -- is documented once, in
`docs/vncdo.md` and `docs/usage.md`, and `docs/llms.txt` gives an agent
each rule as an instruction with a link to it (`specs/docs-structure.md`).
A skill is read where its links may not be followed, so it would have to
restate the rules, and a restated copy drifts from the docs. A skill loads
without the agent fetching anything, but only once a user installs the
plugin, and a
user who configures that much is better served by the MCP server, whose
tools carry the settle and scaling rules themselves.

### Also rejected

- **A `vncdo` daemon / session socket** (`vncdo --session NAME` reusing a
  background connection). It duplicates what the MCP server gives, adds a
  process lifecycle to the CLI, and the step-per-call traps it fixes are
  fixed more cheaply by 3. Revisit only if shell-only agents prove common.
- **Accessibility-tree or OCR output.** VNC carries pixels only; anything
  beyond that is a model's job, and bundling OCR would add a heavy
  dependency to a protocol client.
