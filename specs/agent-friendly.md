# Agent-Friendly vncdotool

Status: design accepted (items 1-7; 8 rejected). Built: 1-7 (`--auth` left out: #568 closed without a report). Exploration of
what would make an AI agent that has to see and drive another machine -- a
VM, a remote desktop, a device with a VNC server -- reach for vncdotool
first, and keep using it once it has.

## Decisions

| # | Item | Decision |
|---|---|---|
| 1a | Positioning copy: PyPI description/keywords, README, docs index | accepted |
| 1b | `vncdo --help` epilogue and `llms.txt` | accepted |
| 2 | Non-interactive safety | accepted; split into 2.0 issues #565, #566 |
| 3 | Pointer and input ergonomics | accepted: additive except `type`, which is #567; `--auth` waits on #568 |
| 4 | MCP server | accepted: `vncdotool[mcp]` extra and registry publishing approved; settle 0.5 s, no batch call in v1 |
| 5 | Scaled screenshots with coordinate mapping | revised: `--scale-down auto\|WxH\|N`, whole scale factors only, replacing `--max-size`; a session is native or scaled throughout |
| 6 | Agent-written scripts | revised: no recording; the agent writes the `.vdo` as it goes, with a `scale-down` line; `-C`/`--workdir` for paths |
| 7 | `--json` | accepted; shape in 7, `capture -` rejected |
| 8 | Skill and plugin | rejected: `llms.txt` carries the same contract |

The 2.0.0 milestone (https://github.com/sibson/vncdotool/milestone/5)
tracks the breaking changes this work found, since they must land in 2.0 or
wait for 3.0:

- #565: `-t/--timeout` now limits **each blocking wait** -- connect and
  handshake, `expect`/`rexpect`, `stable`/`rstable`, `resize`, `capture`'s
  full-screen wait -- not the whole run. Default 60 s, `VNCDOTOOL_TIMEOUT`
  overrides it, 0 is no limit; expiry exits 40 naming the step. The
  whole-run limit is dropped. `vncdo` passes it as each client wait's
  `timeout=`, the bound a library caller uses too. A new `--wait` flag was
  rejected: "wait" already names an action (`stable`, `pause`, the computer
  tools' `wait`). `stable` and `rstable` are bounded at SECONDS plus the timeout, since their minimum
  runtime is SECONDS: under the 60 s default, `stable 90` would otherwise
  always fail. PR #571.
- #566: no password prompt without a controlling terminal (exit 3), plus
  `VNCDOTOOL_PASSWORD`/`USERNAME`/`SERVER`. Not breaking.
- #567: `type` keysyms for `\n`, `\t` and text above U+00FF. The Unicode
  part changes the wire and needs the compatibility design under 3.
- #568: ARD always beats VNC auth (`max(valid_types)` in `rfb.py`).
  Unconfirmed, `needs-info`: `tests/servers/screen-sharing/README.md` says
  current macOS demands ARD anyway.

Nothing else proposed here is breaking: the rest is new commands, opt-in
flags or a new extra.

## Problem

An agent doing computer use runs a loop: look at the screen, decide, act,
look again. Every turn costs a model call, so the plumbing underneath has to
be cheap per step, honest about what is on the screen, and exact about where
the pointer lands. Once the agent has worked a flow out, repeating it through
the model again is the expensive way to do it; a script replays it for
nothing, deterministically, in CI.

vncdotool already has the hard half of that. It speaks every common encoding
against 18 real servers, does VeNCrypt and `ws://`/`wss://`, keeps the pointer
out of captures by default, waits for the screen to settle (`stable`), and
exits with a status grouped by cause. What it lacks is the agent-facing half:

- agents do not find it. Its PyPI summary is "Command line VNC client", its
  keywords are `VNC` and `RFB`, and nothing about it is listed where an agent
  harness looks for tools (MCP registries, skill/plugin marketplaces);
- the CLI reconnects on every invocation, so pointer state, the framebuffer
  and the handshake are all paid for again each step, and a `click` issued
  in a later invocation than its `move` lands at (0, 0);
- nothing returns a screenshot sized for a model, or maps the model's
  coordinates on that screenshot back to the server's;
- nothing is machine-readable beyond the exit status.

This spec ranks the changes that close that gap. Anything that adds a
dependency, a package, a new directory of shipped files or a CI job is marked
**decision** and is the maintainer's call.

## How agents choose a tool today

Four channels, in the order an agent meets them:

1. **Tools already wired into the harness.** An MCP server the user (or an
   org) has configured is offered to the model as typed tools on every turn.
   This is the strongest position there is: the model does not choose
   vncdotool, it is handed it. Getting there means being an MCP server and
   being listed in the registries people install from (the official MCP
   registry's `server.json`, and the community directories). Python MCP
   servers are conventionally launched with `uvx`, so a PyPI-published
   server needs no install step: `uvx --from 'vncdotool[mcp]' vncdo-mcp`.
2. **Skills and plugins.** A Claude Code skill is a `SKILL.md` whose
   description is matched against the task; when "take a screenshot of the
   VM" matches, its body is loaded and the agent follows it. A skill costs
   nothing at runtime, needs no new dependency, and can teach the agent the
   CLI's sharp edges (a position on every pointer action, `stable` before a
   capture, read the exit status). Plugins bundle skills and MCP config together and are installed
   from marketplaces (a git repo with a manifest).
3. **The shell.** An agent with a terminal that already knows vncdotool's
   name runs `vncdo --help` and reads it as its whole manual. Today `--help`
   lists the commands but not the exit codes, not the address forms beyond one
   line, and not the fact that the pointer position does not survive between
   invocations.
4. **The web and the model's training data.** README, PyPI page and the docs
   site are what a model has read about vncdotool, and what a web-search tool
   returns. `llms.txt` (a markdown index at the docs root linking to
   LLM-readable pages) is the cheap, conventional way to make the docs site
   legible to that reader.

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

**Screenshot size.** Anthropic's guidance: display 1024x768 to 1366x768,
nothing above 1920x1080; the API rejects rather than resizes an oversized
image. Long-edge limit 1568 px and about 1.15 MP for earlier models, 2576 px
and about 3.75 MP for the newest; the documented scale factor is
`min(1, 1568/long_edge, sqrt(1.15e6/pixels))`, and the model answers in the
screenshot's pixel space.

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

## The agent loop's needs, against what exists

| Need | Today | Gap |
|---|---|---|
| Act, then see the result, in one call | `vncdo move X Y click 1 stable 1 capture s.png` -- one process, works | the agent must then read the file; no stdout image; settle time is a guess unless it uses `stable` |
| Screenshot sized for the model | full framebuffer, any size | no downscale; a 2560x1440 desktop is sent at full size or the agent resizes it itself |
| Coordinates in screenshot space | server pixels only | an agent that saw a scaled image clicks in scaled pixels; nothing maps them back |
| Pointer state across steps | lost per invocation: `self.x, self.y` start at 0 and are only updated by a server that sends the cursor-position pseudo-encoding (`updatePointerPos`) | `vncdo click 1` after an earlier `vncdo move 100 100` clicks at the origin on most servers -- the single worst trap for a step-per-call agent |
| Never block on a prompt | `getpass` prompts when the server wants a password and `-p` was not given (`VNCDoCLIFactory.requireCredentials`) | an agent shell has no TTY to answer it, and the call hangs |
| Bounded calls | `--timeout` exists, default unbounded | an `expect` or `stable` that never matches hangs the agent's turn |
| Machine-readable outcome | exit status grouped by cause (`docs/usage.md`, Exit Status) | stderr is prose; nothing on stdout says screen size, desktop name, where the pointer is, or which file was written |
| Persistent session | `api.connect()` keeps one, but only from Python | no CLI or tool-protocol surface for it |
| Typing arbitrary text | `type` maps each character with `ord()` | right for Latin-1; wrong keysym for anything above U+00FF, where the X convention is `0x01000000 + codepoint` (rfbproto defers keysyms to the X Window System); a newline in `type` is not `enter` |
| Scrolling | `click 4` / `click 5` (rfbproto: button 4 up, 5 down, 6 left, 7 right) | correct but undiscoverable; no `scroll` verb |

The exit-status design needs no change. Grouping by cause in tens is
exactly what an agent wants to branch on, and is the part to surface rather
than redesign.

## Recommendations

Ranked by impact over effort. Effort: S is under a day, M a few days, L a
week or more.

### 1. Say what it is for (impact high, effort S)

- `pyproject.toml` `description`: "VNC client and CLI for automation,
  testing and AI computer-use agents"; `keywords` gain `automation`,
  `testing`, `computer-use`, `agent`, `mcp` (the last once 4 exists).
- README and `docs/index.md` lead with the positioning the blog post argues:
  see and drive any machine with a VNC server; screenshots that are honest
  (no stray pointer, exact unless asked otherwise); replay what an agent
  worked out as a script in CI.
- `vncdo --help` epilogue gains the exit-status table and one line on
  pointer state ("each invocation is a new connection: put `move` and
  `click` in the same invocation").
- `docs/llms.txt`, served at the site root by mkdocs, linking `usage`,
  `commands`, `library` and this proposal's eventual user doc.

No new dependency. One new file (`llms.txt`).

- As built: `docs/index.md` is now only a `pymdownx.snippets` include of
  the README between `[start:body]` and `[end:body]` markers, because the two
  had drifted into near copies (index was carrying a stale acknowledgement).
  The positioning is a plain list of facts rather than bold-headed claims.

### 2. Make the CLI safe for a non-interactive caller (impact high, effort S)

Decided and filed; see Decisions (#565, #566).

- Never prompt without a controlling terminal. `getpass` reads `/dev/tty`,
  so the test is for a terminal, not `isatty(stdin)`: a script piped on
  stdin that prompts at the terminal keeps working.
- `VNCDOTOOL_PASSWORD` (and `VNCDOTOOL_USERNAME`, `VNCDOTOOL_SERVER`), read
  the way `VNCDOTOOL_DELAY` already is. Besides agents, this keeps the
  password out of `ps` and out of the agent's transcript, where `-p` puts it.
- A default per-wait timeout. An agent cannot be relied on to pass `-t`: a
  skill or `llms.txt` reaches only agents that loaded it, and a harness
  killing a hung shell command leaves the agent a killed process instead of
  exit 40. A per-wait bound fails where the hang is, and never fails a long
  run that is making progress -- which a replayed script (6) is by design.

### 3. Pointer and input ergonomics (impact high, effort S-M)

Compatibility: everything here but `type` is additive. A number after
`click 1` is today a parse error (`unknown cmd "640"`), and `scroll`,
`dclick`, `pointer` and `--auth` are new names, so no script that runs
today changes meaning. `type` is the one behaviour change, and it is #567
in the 2.0 milestone.

- `click BUTTON [X Y]`: an optional position, parsed the way
  `_trailing_fuzz` parses a trailing number, so `click 1 640 400` is one
  self-contained action. Same for `mousedown`/`mouseup`.
- `scroll up|down|left|right [N] [X Y]`, sending N press/release pairs of
  buttons 4-7 as rfbproto's PointerEvent section defines them. Built with
  N defaulting to 1, one notch, so the command says exactly what it sends;
  the MCP tool's `amount=3` is that layer's default. One number is N, two
  are X Y, three are N X Y.
- `dclick BUTTON [X Y]` -- two presses with no delay between.
- `pointer` exposes the client's own `x, y` (already tracked, and corrected
  by the cursor-position pseudo-encoding where a server sends it), as
  `--json` does below; today no command reports it.
- An auth-type choice (`--auth vnc,none,...`) restricting what the client
  offers, which today takes overwriting `RFBClient.SUPPORTED_AUTHS`. **Wire change: check rfbproto's security-type
  sections and the `screen-sharing` fleet entry before designing it.**
- `type` sends `enter` for `\n` and `tab` for `\t` (as `typefile` does), and
  a keysym of `0x01000000 + codepoint` above U+00FF. **Needs checking
  against the fleet** -- which servers honour Unicode keysyms is exactly the
  kind of thing that works on one server and no other. `pastefile` /
  `paste` (ClientCutText) remain the fallback for large or exotic text.

### 4. An MCP server, as an optional extra (impact highest, effort M) -- **decision**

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

**Approved:** the new optional dependency; functional-test scenarios in
the existing job, not a new job, unless the SDK's install time argues
otherwise; a `server.json` for the official MCP registry and a step in
`make release` that publishes it.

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
(`renderScreen()` already does).

| Tool | Arguments | Returns |
|---|---|---|
| `screenshot` | `region?` | PNG image + `{width, height, scale_factor}` |
| `click` | `x, y, button=1, count=1` | screenshot after settle |
| `move` | `x, y` | `{x, y}` |
| `drag` | `x1, y1, x2, y2, button=1` | screenshot after settle |
| `scroll` | `x, y, direction, amount=3` | screenshot after settle |
| `type` | `text` | screenshot after settle |
| `key` | `combo` (vncdo key syntax: `ctrl-alt-del`) | screenshot after settle |
| `stable` | `seconds=1, region?` | screenshot |
| `resize` | `width, height` | `{width, height}` |

Every acting tool takes `screenshot: bool = true` and `settle: float = 0.5`:
after acting it runs `stable settle` (bounded by the server's timeout) and
returns the image -- the "one call that acts and returns a fresh
screenshot". `stable 0.5` waits for half a second without a change, not
half a second flat, so a slow repaint only takes longer; one that pauses
mid-way for more than that needs a larger `settle` or an explicit
`stable`.

No batch call in v1. An agent batches by passing `screenshot=false` to
each action and taking one screenshot at the end, which keeps an error
naming the action that failed. Rejected for now: an `actions` array as in
OpenAI's computer tool and claude-kvm's queue; it saves round trips but one
result for several actions hides which went wrong. It can be added later
without breaking a caller.

**Configuration, not tool arguments, for the target.** Server address,
password and TLS options come from the launch command or `VNCDOTOOL_*`
variables, never from a tool call. A model should not choose which host to
open, and credentials in tool arguments land in transcripts. One server per
MCP process; a second machine is a second configured server.

**Errors.** A failed tool returns `isError` with `{kind, message,
command}`, the `--json` error object of item 7: `kind` is the `ExitStatus`
name (`AUTHENTICATION_FAILED`, `CONNECTION_LOST`, `TIMEOUT`, ...) and
`command` the tool call, so the MCP surface and the CLI share one
vocabulary. A lost connection reconnects on the next call rather than
leaving the process dead.

- As built (`vncdotool/mcp.py`, `docs/mcp.md`): the SDK is pinned
  `mcp>=2.3,<3`, whose server class is `MCPServer` (1.x called it
  `FastMCP`). The connection is opened on the first tool call, not at
  startup, so a client that only lists tools never touches the server.
  Screenshots ask for a full refresh, bounded by `--timeout` on the
  reactor like every other wait. An incremental refresh is answered only
  once something changes, so on a still screen it never returns.
  `click` takes `count` 1-3. `--scale-down` takes what `vncdo
  --scale-down` does and defaults to `auto`; `1` is native. Screenshots
  and `resize` report the `scale_factor`.
- The session drops its connection and reopens it on the next call in
  three cases. The first is a call that fails with `CONNECTION_FAILED`,
  `CONNECTION_LOST`, `AUTHENTICATION_FAILED` or `PROTOCOL_ERROR`. The
  second is `api.ProxyTimeoutError`: the proxy cancels the call, but a
  server that left it unanswered for the whole timeout is not trusted
  with the next one. The third is the server closing the connection,
  which the session checks for before it hands out the client.
- A settle that times out is not a tool error: the action was sent, so
  the result says `"settled": false` rather than inviting a retry. The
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
  from the repository root, not a `make release` step as approved. The
  registry checks that the PyPI release it names exists, so the job runs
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

### 5. Screenshot scaling with coordinate mapping (impact high, effort M)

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
- `--scale-down auto` fits a 1920x1080 box, and the MCP server defaults to it,
  since an MCP server cannot tell which model is calling it.
  Most desktops then go unscaled, as OpenAI prefers; it is the ceiling
  Anthropic's page recommends; and it is inside every Claude 5.x model's
  limit (2691 visual tokens of 4784). It is over the pre-4.7 Claude limit,
  so a user on an older Claude sets `--scale-down 1280x800`. Rejected:
  1440x900 (OpenAI's best-observed downscale, 1716 tokens), which saves
  about a third of the tokens per screenshot but discards detail on the
  common 1920x1080 desktop with no evidence it clicks better; and
  1280x800, safe for every documented model, at more cost in detail.
- `--scale-down` (CLI, off by default; the MCP server's launch option of the
  same name defaults to `auto`) puts a session in one of two modes,
  **native** or **scaled**, for its whole length. There is no per-command
  choice: two capture commands, one for the model and one for references,
  were rejected, since every caller would have to know which to use when.
  - `--scale-down N`: a fixed whole scale factor; `2` halves each side.
  - `--scale-down WxH`: the smallest whole scale factor that fits the screen inside
    that box. `--scale-down auto` is `--scale-down 1920x1080`, below.
  - No flag: native, as before. Fractions (`1.5`) are refused.
  - Rejected spellings: `--scale 1/N`, awkward to type and read; and
    `--scale 2`, which reads as enlarging.
- Whole scale factors because the mapping is then exact: a scaled pixel is an
  N x N block of native pixels, a scaled point maps to native
  `x * N + N // 2`, the block's centre, and the pointer maps back to the
  same scaled point. An odd factor (3440x1440 fitted exactly into a box)
  rounds, so a point can map past the screen edge and the pointer drifts
  by one; the first build (`--max-size`, an exact fit) needed a clamp for
  it. The cost is a smaller image: 3440x1440 in 1280x800 becomes scale factor 3,
  1147x480, where an exact fit gives 1280x536.
- In scaled mode everything is in the scaled space: `capture` and
  `rcapture` write shrunk images (box-filtered, aspect kept), every
  coordinate a command takes -- `move`, `click`, `drag`, `scroll`,
  `rcapture`, `rstable`, `rexpect` -- is scaled, and so are `pointer` and
  `--json`'s `pointer`. `--json`'s `desktop` keeps the native size beside
  the scale factor.
- A capture is stamped with its scale factor in the PNG's metadata. `expect`
  and `rexpect` compare at the reference's scale factor, shrinking the live
  screen by it, whatever mode the session is in: an unstamped reference
  compares natively, a stamped one at its own scale. A reference taken
  under one scale factor is never silently compared at another.
- As built: a screen that N does not divide loses its last partial row
  and column of blocks (under N pixels) from a full capture, so every
  scaled pixel is a whole block and every scaled point lands on the
  screen. A `scale-down` line with no `--scale-down` mixes the scaled client in at
  that line, so the commands before it stay native.
- The scale factor is recomputed on a desktop resize. Client-side only: RFB has
  no portable server-side scaling (UltraVNC's SetScale is one server's).

### 6. Agent-written scripts (impact high, effort S)

The argument of the blog post, made concrete: the agent explores once and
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
- Over MCP the server writes the lines: every acting tool returns `vdo`,
  its step as one `.vdo` line, ending in `stable S` for a settle that
  completed. An agent never holds a screenshot's bytes, only the image, so
  a reference is `screenshot(save="ok.png")`: the server writes the PNG it
  returned, already scaled and stamped, and returns `expect ok.png` (or
  `rexpect ok.png X Y` for a region). Saving is off until `vncdo-mcp
  -C DIR` grants an existing directory at launch, and a name that is not a
  `.png` inside it is refused: the server writes outside the client's own
  file permissions, so the launch command is where that write is granted.

### 7. `--json` for the CLI (impact medium, effort S-M)

One JSON object on stdout when the run ends, success or failure:

    {"exit_status": 0,
     "desktop": {"name": "...", "width": 1280, "height": 800, "scale_factor": 1},
     "pointer": {"x": 640, "y": 400},
     "captures": [{"path": "s.png", "width": 1280, "height": 800}],
     "error": null}

On failure `error` is `{kind, message, command}`: `kind` is the
`ExitStatus` name (`TIMEOUT`, `CONNECTION_FAILED`, ...), `command` the
failing command as typed (`expect done.png 5`), or null before the first
one ran. This is the shape the MCP server's errors take (item 4), so an
agent parses one format whichever front end it uses. The exit status is
unchanged; a separate `status` string was dropped as a restatement of it.

- `desktop` is null when the connection never completed.
- `scale_factor` is 1 unless `--scale-down` (item 5) shrank the captures;
  `captures[].width/height` are the sizes written, so an agent can map a
  coordinate back without opening the file.
- `pointer` is the client's own position (item 3). The `pointer` command
  prints `X Y` to stdout without `--json`; with it, the value lands only in
  the object.
- Today `vncdo` writes nothing to stdout (diagnostics go to stderr), so the
  object is the whole of stdout and needs no framing.
- It is opt-in, not switched on when stdout is not a terminal: a script
  piping `vncdo` today must not start receiving JSON.
- As built: a usage error found once options are parsed (a bad command, an
  out-of-range `--timeout`) still prints the object, `kind` `USAGE`; one
  argparse raises while parsing them (an unknown option, a non-number
  `--delay`) cannot, since `--json` is not known yet, and exits 2 with
  stdout empty. `command` is the command as `shlex.join` writes it back,
  except that `type` shows the length of its text (`type '<7 characters>'`)
  rather than the text: what an agent types is often a password, and the
  object lands in its transcript.

This is what lets a shell-only agent (no MCP) parse an outcome instead of
reading prose, and gives it the screen size without a capture.

Rejected: `capture -`, writing the PNG to stdout. An agent reads a file as
easily as a pipe, so `capture shot.png` then reading the file does the same
job, and a second stdout payload would have to be fenced off from `--json`.

### 8. A skill, and a plugin (impact medium, effort S) -- rejected

A `SKILL.md` teaching the CLI's contract, packaged as a Claude Code plugin
with the MCP config from 4. Rejected: `docs/llms.txt` carries the same
contract -- a position on every pointer action, `VNCDOTOOL_PASSWORD`, the
exit-status groups, `--json`, `--scale-down`, writing the `.vdo` as it
goes -- and a second copy would drift from it. A skill loads without the
agent fetching anything, but only once a user installs the plugin, and a
user who configures that much is better served by the MCP server, whose
tools carry the settle and scaling rules themselves.

### Not recommended

- **A `vncdo` daemon / session socket** (`vncdo --session NAME` reusing a
  background connection). It duplicates what the MCP server gives, adds a
  process lifecycle to the CLI, and the step-per-call traps it fixes are
  fixed more cheaply by 3. Revisit only if shell-only agents prove common.
- **Accessibility-tree or OCR output.** VNC carries pixels only; anything
  beyond that is a model's job, and bundling OCR would add a heavy
  dependency to a protocol client.

## Ranking

| # | Change | Impact | Effort | Decision |
|---|---|---|---|---|
| 1 | Positioning: PyPI, README, `--help`, `llms.txt` | high | S | -- |
| 2 | Non-interactive safety: no TTY prompt, env vars, default timeout var | high | S | -- |
| 3 | `click X Y`, `scroll`, `dclick`, Unicode `type` | high | S-M | -- |
| 4 | MCP server as `vncdotool[mcp]` | highest | M | approved |
| 5 | Scaled screenshots with coordinate mapping | high | M | -- |
| 6 | Agent-written `.vdo` with a `scale-down` line; `-C`/`--workdir` | high | S | -- |
| 7 | `--json` | medium | S-M | -- |
| 8 | Skill and plugin | medium | S | rejected |

## Testing

Per the repo's conventions: unit tests in `tests/unit/` drive the protocol
class with a mocked transport and never start the reactor -- coordinate
mapping, `click X Y` parsing, `scroll` button masks, Unicode keysyms and the
scale factor stamp are all testable there. Whole-client behaviour goes in
the functional suite against the fleet: `--json` output and the no-TTY
password failure through `vncdo` subprocesses, and the MCP server through a
stdio client subprocess, one case per fleet server through `load_tests`.
Unicode `type` needs the fleet answer before it ships: one case per server,
generated, so a server that ignores Unicode keysyms names itself.
