# Key Repeat and a Fast Drag

Two frictions an agent-usability eval (Claude Haiku driving a 2560x1440
TigerVNC desktop with Firefox through `vncdo` and `vncdo-mcp`) ran into, and
how each was answered: no way to press a key N times, and a CLI `drag` too
slow to use.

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
  command is never swallowed. `key 5 3`
  presses `5` three times.
- `.vdo`: the same line, `key right 50`, so the agent appends what it ran.
- MCP: `key(combo, count=1, screenshot, stable)`, the name `click` already
  uses for its repeat. A `count` under 1 is a usage error. Its `vdo` is
  `key right 50`, `count` 1 writes `key right`. A `stable` wait or
  screenshot, when asked for, comes once, after the last press.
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

A drag paced at one pixel per 0.2 s takes 80 s for 400 px, and agents switch
to `mousedown`/`move`/`mouseup`. That jump is one motion event: a
Firefox range input follows it, but HTML5 drag-and-drop needs motion past
a threshold, then more motion and a moment at the target before the
release, or it never starts or drops nowhere.

The two surfaces differ: CLI `drag X Y` only moves and presses nothing, so
`mousedown`/`mouseup` around it make the drag and it can chord buttons, while
MCP `drag(x1, y1, x2, y2, button)` presses, moves and releases. Both use one
pacing, owned by the client:

- `mouseDrag(x, y)` moves in `DRAG_STEPS` (10) evenly spaced steps whatever
  the distance, pausing `DRAG_STEP_PAUSE` (0.02 s) after every step including
  the last. Fixed duration, independent of distance: 0.2 s. The pause after
  the last step is the dwell at the target that a toolkit needs before a
  `mouseup`.
- `mouseDrag`'s `step` argument is the number of steps, not pixels per step,
  with no compatibility mode (#616).
- MCP `drag` writes its `vdo` as the CLI's recipe,
  `mousedown 1 400 300 drag 800 300 mouseup 1`.
- Not scaled by `--warp`: warp speeds up `pause` in a replay, and a drag
  that a toolkit no longer sees as one is a broken replay, not a fast one.
- Wire: a PointerEvent carries a position and the button mask, no
  timestamp (rfbproto, PointerEvent); the server stamps events as they
  arrive, so the client's pauses are the only pacing a toolkit sees.
  Network jitter can bunch them up, which is why the steps pause rather
  than relying on count alone.
- The numbers hold for HTML5 drag-and-drop in Firefox on TigerVNC: the evals'
  `drag` task passes through both `vncdo` and MCP (`evals/RESULTS.md`). If a
  toolkit drops nowhere, lengthen `DRAG_STEP_PAUSE`, not `DRAG_STEPS`; the
  budget is about a second.
- Rejected: `drag BUTTON X1 Y1 X2 Y2` on the CLI, matching MCP's
  press-move-release in one command. It changes what `drag` means for
  every existing script, and the three-command recipe is already short.
- Rejected: a `--drag-speed` option. An agent does not know what speed a
  toolkit needs; the library should.
