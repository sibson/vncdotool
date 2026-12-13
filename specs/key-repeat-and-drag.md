# Key Repeat and a Fast Drag

Status: design accepted and built; the Firefox drag-and-drop check on the eval desktop is still to run. Two frictions an agent-usability eval
(Claude Haiku driving a 2560x1440 TigerVNC desktop with Firefox through
`vncdo` and `vncdo-mcp`) ran into: no way to press a key N times, and a
CLI `drag` too slow to use.

## Decisions

| # | Item | Decision |
|---|---|---|
| 1 | Key repeat | accepted: `key KEY [N]` on the CLI, `key(combo, count=1)` over MCP |
| 2 | Fast drag | accepted: `drag X Y` keeps its meaning (a paced move, no button) and finishes in a fixed ~0.2 s; MCP `drag` calls it |

### 1. Key repeat

The agent had to press Right 50 times to move a range slider. Its
allowlist refused a shell loop, so it wrote `key right` fifty times in one
`vncdo` call.

- CLI: `key KEY [N]` presses and releases KEY N times. N is a whole
  number of 1 or more. It follows `scroll DIR [N]`: an optional trailing
  count, read only when the next argument is a number, so a following
  command is never swallowed and every existing line parses as before
  (`key right 50` is today an error, `unknown cmd "50"`). `key 5 3`
  presses `5` three times.
- `.vdo`: the same line, `key right 50`, so the agent appends what it ran.
- MCP: `key(combo, count=1, screenshot, settle)`, the name `click` already
  uses for its repeat. A `count` under 1 is a usage error. Its `vdo` is
  `key right 50`, `count` 1 writes `key right`. One settle and one
  screenshot after the last press, not per press.
- `keydown` and `keyup` take no count: a repeated hold is meaningless.
- Wire: N full KeyEvent down/up pairs, back to back, like `type`. RFB
  reserves repeated downs without an up for client-side autorepeat
  (rfbproto, KeyEvent), which a server may treat differently from typed
  presses; N presses is what a person pressing N times sends. `--delay`,
  which `type` already applies between characters, applies between
  presses.
- No upper bound beyond the per-wait `--timeout`, which does not apply to
  sending: a press costs two 8-byte messages.
- Library: no new API. The command layer and `Session.key` loop over
  `keyPress`, as `type` does.
- Rejected: `key right*50`. `*` is a glob character: zsh refuses the
  word unquoted (`no matches found`), and bash passes it through only
  while nothing in the directory matches. Agents rarely quote.
- Rejected: `key --repeat 50 right`. No command takes a flag; a word
  starting `-` after the commands is the `options go before the commands`
  error, and keeping it so is what makes that message reliable.
- Rejected: a `keys` command. A second verb for the same key with a count
  is vocabulary an agent has to learn, where `scroll` already taught it
  `[N]`.

### 2. Fast drag

`drag X Y` moves one pixel per 0.2 s, so 400 px takes 80 s, and agents
switch to `mousedown`/`move`/`mouseup`. That jump is one motion event: a
Firefox range input follows it, but HTML5 drag-and-drop needs motion past
a threshold, then more motion and a moment at the target before the
release, or it never starts or drops nowhere.

The two surfaces already differ:

- CLI `drag X Y` only moves; it presses nothing. `mousedown`/`mouseup`
  around it make the drag, which also lets it chord buttons.
- MCP `drag(x1, y1, x2, y2, button)` presses, moves in `DRAG_STEPS` (10)
  steps with `DRAG_STEP_PAUSE` (0.02 s) before each, and releases: 0.2 s
  for any distance. Its `vdo` spells that out as 22 commands
  (`move`, `mousedown`, ten `pause`/`move` pairs, `mouseup`), because CLI
  `drag` is too slow to replay it.

Proposal: one pacing, owned by the client, used by both.

- `mouseDrag(x, y)` moves in at most `DRAG_STEPS` evenly spaced steps
  (fewer for a distance under 10 px, one pixel each), pausing
  `DRAG_STEP_PAUSE` after every step including the last. Fixed duration,
  independent of distance: 0.2 s. The pause after the last step is the
  dwell at the target that a toolkit needs before a `mouseup`.
  `DRAG_STEPS` and `DRAG_STEP_PAUSE` move from `mcp.py` to `client.py`.
- `mouseDrag`'s `step` argument stays, meaning pixels per step, so no
  library call breaks; a caller who passes it gets the new pause between
  steps rather than 0.2 s. It is no longer used by `vncdo`.
- CLI `drag X Y` keeps its meaning, a paced move with no button. The
  documented recipe becomes `mousedown 1 X1 Y1 drag X2 Y2 mouseup 1`, in
  `docs/commands.md` and `llms.txt`.
- MCP `drag` keeps its signature and calls `mouseDown`, `mouseDrag`,
  `mouseUp`. Its `vdo` becomes the same recipe:
  `mousedown 1 400 300 drag 800 300 mouseup 1`.
- Not scaled by `--warp`: warp speeds up `pause` in a replay, and a drag
  that a toolkit no longer sees as one is a broken replay, not a fast one.
- Wire: a PointerEvent carries a position and the button mask, no
  timestamp (rfbproto, PointerEvent); the server stamps events as they
  arrive, so the client's pauses are the only pacing a toolkit sees.
  Network jitter can bunch them up, which is why the steps pause rather
  than relying on count alone.
- Verification before the numbers are fixed: the eval desktop (TigerVNC,
  Firefox) with a range input and an HTML5 drag-and-drop pair, driven by
  `vncdo` and by MCP `drag`. If drag-and-drop drops nowhere, lengthen
  `DRAG_STEP_PAUSE`, not `DRAG_STEPS`; the budget is about a second.
- Rejected: `drag BUTTON X1 Y1 X2 Y2` on the CLI, matching MCP's
  press-move-release in one command. It changes what `drag` means for
  every existing script, and the three-command recipe is already short.
- Rejected: a `--drag-speed` option. An agent does not know what speed a
  toolkit needs; the library should.
