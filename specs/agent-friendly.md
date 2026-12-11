# Agent-Friendly vncdotool

Status: design accepted (items 1-7; 8 deferred). Built: 1, 3, 4, 5, 6, 7 (`--auth` left out: #568 closed without a report). Exploration of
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
| 5 | Scaled screenshots with coordinate mapping | accepted; vendor-neutral `--max-size`, MCP default 1920x1080 |
| 6 | Record then replay | accepted; does not depend on 4 (see 6); checkpoints are agent-chosen; `stable` recorded after every action |
| 7 | `--json` | accepted; shape in 7, `capture -` rejected |
| 8 | Skill and plugin | deferred until the others land |

The 2.0.0 milestone (https://github.com/sibson/vncdotool/milestone/5)
tracks the breaking changes this work found, since they must land in 2.0 or
wait for 3.0:

- #565: `-t/--timeout` now limits **each blocking wait** -- connect and
  handshake, `expect`/`rexpect`, `stable`/`rstable`, `resize`, `capture`'s
  full-screen wait -- not the whole run. Default 60 s, `VNCDOTOOL_TIMEOUT`
  overrides it, 0 is no limit; expiry exits 40 naming the step. The
  whole-run limit is dropped. Same meaning as `api.py`'s per-call
  `client.timeout`. A new `--wait` flag was rejected: "wait" already names
  an action (`stable`, `pause`, the computer tools' `wait`). `stable` and
  `rstable` are bounded at SECONDS plus the timeout, since their minimum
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

A review on 2026-12-11 added the following, none built yet: key names as
computer-use models write them, and a clipboard read (3); modifiers, holds,
a change signal, annotations, a timeout under the client's and a confined
session directory (4); zoom and the result-size check (5); secrets by
reference and what a failed step records (6); an agent-in-the-loop eval
(Testing).

Against what items 3-7 built before that review (#584-#589), the additions
are new work except where they touch the following:

- Already matching: a failed `vncdo` invocation records the commands that
  completed and not the failing one (6); region and checkpoint coordinates
  are in scaled space (5); `checkpoint` takes a name, not a path (4, 6).
- Differs, and changes built behaviour if adopted:
  - MCP files: `checkpoint` writes beside `--record FILE` and is a usage
    error without it; `export_script` takes no argument, returns the text,
    and lands on disk only through `--record`. The review's `--session-dir`
    (a temporary directory by default) and `export_script(name?)` replace
    both, and `info` would report the directory.
  - The checkpoint name pattern built is `[A-Za-z0-9_][A-Za-z0-9_.-]*`,
    shared by `vncdo` and the MCP server through `vdo.is_checkpoint_name`;
    the review's `[A-Za-z0-9][A-Za-z0-9._-]*` refuses a leading `_`.
  - The MCP per-wait default is built as the CLI's 60 s, not 30 s.
  - A region screenshot is shrunk by the full screen's scale, not zoomed;
    `rcapture` under `--max-size` does the same, so the open question in 5
    has today's answer "no zoom".
  - `--record`'s help does not yet say that `type` is recorded verbatim;
    `docs/usage.md` does.
- Not built: `+` key syntax and the new key names, `clipboard`, `paste`,
  `modifiers`, `hold_key`, `mouse_down`/`mouse_up`, `type_secret` and
  `--secret`, `typeenv`, `changed`/`changed_region`, `readOnlyHint`,
  progress notifications, the script's size comment, and the eval.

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
   CLI's sharp edges (move before click, read the exit status). Plugins bundle skills and MCP config together and are installed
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

"Today" is 1.x, as surveyed before this work began. The prompt and timeout
rows were closed by #565 and #566, typing by #567, scrolling by item 3 and
the machine-readable outcome by item 7.

| Need | Today | Gap |
|---|---|---|
| Act, then see the result, in one call | `vncdo move X Y click 1 stable 1 capture s.png` -- one process, works | the agent must then read the file; no stdout image; settle time is a guess unless it uses `stable` |
| Screenshot sized for the model | full framebuffer, any size | no downscale; a 2560x1440 desktop is sent at full size or the agent resizes it itself |
| Coordinates in screenshot space | server pixels only | an agent that saw a scaled image clicks in scaled pixels; nothing maps them back |
| Pointer state across steps | lost per invocation: `self.x, self.y` start at 0 and are only updated by a server that sends the cursor-position pseudo-encoding (`client.py:822`) | `vncdo click 1` after an earlier `vncdo move 100 100` clicks at the origin on most servers -- the single worst trap for a step-per-call agent |
| Never block on a prompt | `getpass` prompts when the server wants a password and `-p` was not given (`command.py:104`) | an agent shell has no TTY to answer it, and the call hangs |
| Bounded calls | `--timeout` exists, default unbounded | an `expect` or `stable` that never matches hangs the agent's turn |
| Machine-readable outcome | exit status grouped by cause (`docs/usage.md`, Exit Status) | stderr is prose; nothing on stdout says screen size, desktop name, where the pointer is, or which file was written |
| Persistent session | `api.connect()` keeps one, but only from Python | no CLI or tool-protocol surface for it |
| Typing arbitrary text | `type` maps each character with `ord()` (`client.py:280`) | right for Latin-1; wrong keysym for anything above U+00FF, where the X convention is `0x01000000 + codepoint` (rfbproto defers keysyms to the X Window System); a newline in `type` is not `enter` |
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
  `info` and `--json` do below; today no command reports it.
- An auth-type choice (`--auth vnc,none,...`) restricting what the client
  offers, which today takes overwriting `RFBClient.SUPPORTED_AUTHS`. **Wire change: check rfbproto's security-type
  sections and the `screen-sharing` fleet entry before designing it.**
- `type` sends `enter` for `\n` and `tab` for `\t` (as `typefile` does), and
  a keysym of `0x01000000 + codepoint` above U+00FF. **Needs checking
  against the fleet** -- which servers honour Unicode keysyms is exactly the
  kind of thing that works on one server and no other. `pastefile` /
  `paste` (ClientCutText) remain the fallback for large or exotic text.
- Key names as a computer-use model writes them. Anthropic's computer tool
  documents its `key` action in xdotool syntax (`ctrl+s`, `Return`,
  `Page_Down`), and that is what an agent types into `vncdo key` unprompted.
  Today each fails: `_decodeKey` splits on `-` only, `KEYMAP` holds
  lower-case short names (`esc`, `bsp`, `pgdn`), and an unknown name reaches
  `ord()` and raises `TypeError`. So:
  - a combination with no `-` in it splits on `+`. One with a `-` splits as
    it does today, so `ctrl-+` keeps meaning control and plus; `plus` joins
    `minus` as a name for the other form;
  - a name of more than one character is matched lower-cased with
    underscores dropped, and `KEYMAP` gains the X keysym spellings that
    produces (`escape`, `backspace`, `pageup`, `pagedown`, `prior`, `next`,
    `insert`, `control`, `superl`, `superr`) plus `cmd` and `win` for
    `super`. A single character stays case-sensitive: `A` is not `a`;
  - a name still unknown is a usage error naming it, not a traceback.

  Additive: every spelling this accepts raises today.
- `clipboard` prints the server's most recent cut text (ServerCutText,
  which `copy_text` only logs today), and `--json` gains a `clipboard`
  field. It is the one way to read text off the remote machine exactly
  rather than from pixels: `key ctrl-c pause 0.5 clipboard`. A server sends
  cut text only when its clipboard changes and only with clipboard sharing
  on, so the value is null until then. RFC 6143 makes it Latin-1; UTF-8
  needs the extended-clipboard pseudo-encoding. **Wire change: check
  rfbproto before designing that part, and the fleet for which servers send
  cut text at all.**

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

**Tools.** Names follow the action vocabulary Anthropic's and OpenAI's
computer tools share (screenshot, click, type, key, scroll, drag, wait), one
tool per action as Anthropic's newest toolset does, so an agent's prior
transfers. Beyond the client, this layer must track the pointer,
reconnect, scale, settle, and render to memory rather than a temp file
(`renderScreen()` already does).

| Tool | Arguments | Returns |
|---|---|---|
| `screenshot` | `region?` | PNG image + `{width, height, scale}`; a region is a zoom (see 5) |
| `click` | `x, y, button=1, count=1, modifiers?` | screenshot after settle |
| `move` | `x, y` | `{x, y}` |
| `drag` | `x1, y1, x2, y2, button=1, modifiers?` | screenshot after settle |
| `mouse_down`, `mouse_up` | `x, y, button=1` | `{x, y}` |
| `scroll` | `x, y, direction, amount=3, modifiers?` | screenshot after settle |
| `type_text` | `text` | screenshot after settle |
| `type_secret` | `name` | screenshot after settle (see 6) |
| `key` | `combo` (`ctrl-alt-del` or `ctrl+alt+Delete`, see 3) | screenshot after settle |
| `hold_key` | `combo, seconds` | screenshot after settle |
| `clipboard` | -- | the server's last cut text, or null (see 3) |
| `paste` | `text` | sets the server's clipboard; the agent then sends the paste key |
| `wait_stable` | `seconds=1, region?` | screenshot |
| `resize` | `width, height` | `{width, height}` |
| `info` | -- | desktop name, size, pointer, negotiated encoding and pixel format, session directory |
| `checkpoint` | `name, region?` | the reference image it saved (see 6) |
| `export_script` | `name?` | the session as a `.vdo` script (see 6) |

`modifiers` is a key combination held around the action (`shift`,
`ctrl+shift`), which is how Anthropic's click actions take one and what
multi-select needs. Keys are never left down across calls: `modifiers` and
`hold_key` release before returning, so a failed or forgotten call cannot
leave the remote machine with a stuck modifier. `mouse_down`/`mouse_up`
are the exception, for a drag the agent has to steer; a reconnect
releases the button.

`screenshot`, `info`, `clipboard` and `wait_stable` carry `readOnlyHint`,
which clients use to skip a permission prompt.

Every acting tool takes `screenshot: bool = true` and `settle: float = 0.5`:
after acting it runs `stable settle` (bounded by the server's timeout) and
returns the image -- the "one call that acts and returns a fresh
screenshot". `stable 0.5` waits for half a second without a change, not
half a second flat, so a slow repaint only takes longer; one that pauses
mid-way for more than that needs a larger `settle` or a `checkpoint`. It
is the same 0.5 s `--record` writes (item 6), so a session and its replay
wait alike.

Every acting tool also returns `changed` and, when true, `changed_region`:
the framebuffer before the action against the one after the settle. It
tells the agent a click landed on nothing without it comparing two images,
and when `changed` is false the image is left out, since the agent already
holds an identical one. That is the largest token saving on offer:
`screenshot` itself always returns the image.

**Timeout.** The server's per-wait default is 30 s, not the CLI's 60: a
wait that outlives the client's own tool-call timeout gets the agent a
cancelled call instead of `TIMEOUT` naming the step. **Needs checking:**
the MCP SDKs' default request timeout (60 s in the TypeScript SDK when
last read) and what the common clients set. A call carrying a progress
token gets progress notifications while it waits, which clients may count
as liveness.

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

The same goes for the filesystem and the environment. Checkpoint images
and exported scripts are written to one session directory, given at launch
(`--session-dir`, a fresh temporary directory otherwise) and reported by
`info`. `checkpoint` and `export_script` take a name, not a path, matching
`[A-Za-z0-9][A-Za-z0-9._-]*`; anything else is a usage error. `type_secret`
types only variables named at launch (`--secret NAME`, repeatable): with
no list, a model could type any variable in the server's environment onto
the screen and read it back from the screenshot.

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
  Screenshots ask for a full refresh: an incremental one is answered only
  once something changes, so on a still screen it never returns.
  `checkpoint` needs `--record FILE`, the directory `NAME.png` goes in,
  and is a `USAGE` error without it; `export_script` works either way
  from the lines kept in memory, and takes no `path`: a model choosing
  where a file is written is the host choice above again, and a screen
  can prompt-inject it. `--record FILE` is where a script lands. `click` takes `count` 1-3 (a triple
  click is recorded as `dclick` then `click`), `drag` is recorded as
  `mousedown`, `drag`, `mouseup`, and `resize` also returns the scale.
  A connection is dropped and reopened on the next call after any of
  `CONNECTION_FAILED`, `CONNECTION_LOST`, `AUTHENTICATION_FAILED`,
  `PROTOCOL_ERROR` or `ERROR`, not only a lost one.
- A settle that times out is not a tool error: the action was sent, so it
  is recorded (without its `stable`, since none happened) and the result
  says `"settled": false`. The wait is bounded on the reactor
  (`stableScreen(timeout=)`), because the proxy queues each call behind the
  last and an unbounded watch on a busy screen would block every later one.
- The functional scenario (`tests/functional/test_mcp.py`) drives
  `vncdo-mcp` over stdio against every scene server, compares each
  checkpoint with the scene's oracle image, and replays the recorded
  script with `vncdo`. It opens no second connection while the session
  is up: the fleet's KasmVNC refuses one, exiting 20, and drops the first.
- `server.json` is at the repository root, and `publish.yml`'s
  `publish-to-mcp-registry` job publishes it, with only `contents: read`
  and `id-token: write`, not `make release` as approved: the
  registry checks that the PyPI release it names exists, so a
  `make release` step would race the upload the tag starts. The job runs
  after that upload, stamps the tag's version into `server.json`, and
  publishes with a pinned `mcp-publisher` whose sigstore bundle is
  verified against the registry's release workflow, logging in with
  GitHub OIDC so no token is stored. Decided 2026-12-11.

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
- The MCP server defaults to `max_size=1920x1080`, a `WxH` box like the
  CLI flag, since an MCP server cannot tell which model is calling it.
  Most desktops then go unscaled, as OpenAI prefers; it is the ceiling
  Anthropic's page recommends; and it is inside every Claude 5.x model's
  limit (2691 visual tokens of 4784). It is over the pre-4.7 Claude limit,
  so a user on an older Claude sets `max_size=1280x800`. Rejected:
  1440x900 (OpenAI's best-observed downscale, 1716 tokens), which saves
  about a third of the tokens per screenshot but discards detail on the
  common 1920x1080 desktop with no evidence it clicks better; and
  1280x800, safe for every documented model, at more cost in detail.
- `--max-size WxH` (CLI, off by default) / `max_size` (MCP launch option):
  captures are resized with
  aspect ratio kept, Lanczos, and every coordinate the caller supplies to
  an acting or capturing command -- `move`, `click`, `drag`, `scroll`,
  `rcapture`, `rstable` -- is in that scaled space and mapped back with
  rounding to the server's. `expect` and `rexpect` are the exception
  below, region included, since their reference image is native.
- The scale is computed from the framebuffer size after the handshake and
  recomputed on a desktop resize; `info` and every screenshot report it.
- Client-side only. RFB has no portable server-side scaling (UltraVNC's
  SetScale is one server's), and the framebuffer must stay native for
  `expect` and replay to stay exact.
- `expect` against a reference image stays in native pixels: a reference
  captured at one scale must not silently compare at another.
- A region is a zoom. The MCP `screenshot`'s `region`, like `checkpoint`'s,
  is given in the scaled screenshot's coordinates; the native pixels under
  it are cropped and fitted to the `max_size` box on their own, so a region
  smaller than the box comes back unscaled. That recovers the detail
  scaling discards, as the `zoom` action of Anthropic's tool and
  oriel-vnc's `vnc_zoom` do. The result names the region and its own
  `scale`; a zoomed image is for reading, and clicks stay in the full
  screenshot's coordinates. Whether `rcapture` under `--max-size` does the
  same, with `captures[]` carrying a scale and origin per capture, is to
  settle while 5 is built.
- **Needs checking:** the size of a 1920x1080 PNG as an MCP image result
  against the result limits clients enforce. If a busy desktop exceeds
  one, the choice is a smaller default box or a lossy format, and a lossy
  screenshot is not the exact capture the positioning claims.
- As built: the pointer goes out the way coordinates come in, so `pointer`
  and `--json`'s `pointer` are in scaled pixels too, while `--json`'s
  `desktop` keeps the native size beside the scale. `dclick`, `mousedown`
  and `mouseup` take scaled positions like `click`. The scale lives in
  `ScaledMixin`, which `apply_max_size(factory, size)` mixes into the
  factory's protocol class, the way `apply_dialect` does: its `mouseMove`,
  `mouseDrag`, `captureRegion` and `stableRegion` take scaled values, its
  `pointer` reads back scaled, and a capture is shrunk where it is
  written. `VNCDoToolClient` stays native-only, so a caller without
  `--max-size` runs the same code as before; the MCP server mixes it in
  too. Nothing else reads the shrunk image.

### 6. Record then replay (impact high, effort M)

The argument of the blog post, made concrete: the agent explores once; the
session is exported as a `.vdo` script that `vncdo` replays in CI with no
model in the loop.

It does not need the MCP server; the first draft tied it there only because
that is where a long session lives. Recording is a writer both front ends
share:

- `vncdo --record FILE` appends each invocation's commands to FILE, so a
  shell agent's sequence of calls is the script. The MCP server feeds the
  same writer per tool call.
- Rejected: recording through `vnclog`. It works for any client, but
  records raw key and pointer events with no settle waits and no
  checkpoints, so its replay is timing-dependent.

Either way:

- One `.vdo` line per action, in native coordinates (scale removed), so the
  script replays at any screenshot size.
- Agent think-time is not recorded as `pause`. Every acting command is
  followed in the script by a `stable` -- the one the MCP server actually
  waited on, and under `vncdo --record` the same settle default (0.5 s),
  since a CLI action waits for nothing itself. Recording only what the
  agent ran was rejected: an agent rarely types `stable` between steps, so
  its replay would race the screen. A surplus `stable` costs half a second
  and is one line to delete; a missing one is a flaky replay.
  `screenshot` calls become nothing.
- Checkpoints are chosen by the agent, not taken after every step: a
  clock, a blinking caret or a notification would fail an automatic
  checkpoint on every replay, while the agent knows which screen states
  matter ("the dialog is open"). A `checkpoint NAME [X Y W H]` command
  (an MCP tool of the same name) writes the settled screen, or that
  region, as `NAME.png` beside the script and appends `expect` (or
  `rexpect`) with the default fuzz, so a replay fails loudly, with exit
  30/40, when the target drifts. Without `--record` it is a usage error.
  A script with no checkpoints only proves the keystrokes were sent.
- `vnclog` already writes `.vdo` for a human driving a viewer; the line
  format and its writer should be shared, not duplicated.
- A secret is recorded by reference. `--json` hides what `type` typed, but
  a script has to replay it, so a recorded `type hunter2` is a password in
  a file bound for a repository. `typeenv NAME` types the value of an
  environment variable and is recorded as written; the MCP tool is
  `type_secret` (item 4). A plain `type` is recorded verbatim, and the
  help for `--record` says so.
- A step that fails records nothing. The commands of an invocation that
  completed before the failure are recorded, since they did act on the
  screen; the failing command and any after it are not. A dead end the
  agent backed out of is still in the script: it is a text file, and
  pruning it is the agent's edit to make.
- The script opens with a comment giving the framebuffer size it was
  recorded at. Nothing enforces it: a replay at another size fails at its
  first checkpoint, and the comment says why.
- As built (`vncdotool/vdo.py`): `vdo_line` formats a line for both
  `vnclog` and `--record`; `Recorder` appends and flushes per line, and
  `acted(settle=)` takes the settle the MCP server actually waited. Only a
  command that succeeds is written, so a failed attempt leaves nothing to
  delete. Native coordinates come from the client after the action ran
  (`click` is written with the position it happened at, even when none
  was given, so the script does not depend on a previous invocation), not
  from mapping the typed ones a second time. `checkpoint` waits `stable
  0.5` itself before saving, since under `--record` the recorded `stable`
  is not waited on live; its image is native whatever `--max-size` says.
  Reference paths are written as `dirname(FILE)/NAME.png`, so a script
  replays from the directory it was recorded from; resolving script-relative
  paths would change every existing script's meaning. `capture`, `rcapture`
  and `pointer` record nothing; an explicit `pause` is kept.

### 7. `--json` for the CLI (impact medium, effort S-M)

One JSON object on stdout when the run ends, success or failure:

    {"exit_status": 0,
     "desktop": {"name": "...", "width": 1280, "height": 800, "scale": 1.0},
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
- `scale` is 1.0 unless `--max-size` (item 5) shrank the captures;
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

### 8. A skill, and a plugin (impact medium, effort S) -- **decision**

A `SKILL.md` ("Drive a VM or remote desktop over VNC: screenshot, click,
type, wait for the screen, replay as a script") that teaches the CLI's
contract: move and click in one invocation, `stable` before a capture, branch on the exit-status group, `VNCDOTOOL_PASSWORD` rather than
`-p`. Packaged as a Claude Code plugin alongside the MCP config from 4, in
this repo (`.claude-plugin/`) or a separate marketplace repo. New shipped
files and a place to publish them, hence a decision. Deferred until the
others land, so the skill documents the CLI as it ends up rather than the
traps it has today.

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
| 2 | Non-interactive safety: no TTY prompt, env vars, default per-wait timeout | high | S | -- |
| 3 | `click X Y`, `scroll`, `dclick`, Unicode `type` | high | S-M | -- |
| 4 | MCP server as `vncdotool[mcp]` | highest | M | approved |
| 5 | Scaled screenshots with coordinate mapping | high | M | -- |
| 6 | `--record` / export session as `.vdo` with checkpoints | high | M | -- |
| 7 | `--json` | medium | S-M | -- |
| 8 | Skill and plugin | medium | S | new shipped files, marketplace |

Suggested order: 1 and 2 first (2 is in flight as #565/#566); 3 once its
compatibility design settles; then 5, which both the CLI and MCP need; 6's
shared writer before 4, so the MCP server records from its first release;
then 4; 8 last.

## Testing

Per the repo's conventions: unit tests in `tests/unit/` drive the protocol
class with a mocked transport and never start the reactor -- coordinate
mapping, `click X Y` parsing, `scroll` button masks, Unicode keysyms and the
`.vdo` export writer are all testable there. Whole-client behaviour goes in
the functional suite against the fleet: `--json` output and the no-TTY
password failure through `vncdo` subprocesses, and the MCP server through a
stdio client subprocess, one case per fleet server through `load_tests`.
Unicode `type` needs the fleet answer before it ships: one case per server,
generated, so a server that ignores Unicode keysyms names itself.

None of that puts an agent in the loop, and the tool names and
descriptions are what an agent actually reads. An eval would: a model
given the MCP server and a fixed task against one fleet server (open a
terminal, type a line, confirm it by checkpoint), scored on whether the
exported script replays. It needs an API key and costs money per run, so
it stays off CI, run by hand before a release that changes a tool's name
or description. A new make target and a key to hold -- **decision**, not
yet made.
