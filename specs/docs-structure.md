# Documentation Structure

Status: accepted, not built. Follows #617, which gave each agent-facing fact one home and
found that "CLI behaviour lives in `usage.md` and `commands.md`" left most CLI
facts with two candidate homes.

## Rule

Every fact has one home. Any other page that needs the fact links to that
home, or includes a shared fragment from `docs/snippets/` when the reader
should not have to leave the page. Every page has one job, and the job decides
which facts belong there. Docs describe how things work now; history goes in
`CHANGELOG.md` and commit messages. `upgrading.md` is the one page about the
past, and only the part of it a user has to act on.

## Pages and their jobs

| Page | Job | Holds |
|---|---|---|
| `README.md` (also `docs/index.md`) | pitch, quick start, server support | what vncdotool is for, one `vncdo` and one `vncdo-mcp` example, the server support tiers, where to get help. It is the docs site's front page, so server support lives here. |
| `install.md` | getting it installed | pip, the `[mcp]` extra, `uvx`, platform notes |
| `usage.md` | task guide | worked examples by task: send keys, click, capture, wait for a screen, run and record scripts, script for a model. Links to the reference for every rule it relies on. |
| `vncdo.md` (new) | `vncdo` program reference | every option, the environment variables, server addresses, the exit-status table, `--json`, `--scale-down`, `--cursor`, encodings, TLS, `--dialect`, the no-terminal password rule |
| `commands.md` | command language reference | each command as written after `vncdo` or in a `.vdo` script, its arguments, and how it fails; how scripts are read |
| `vnclog.md` (new) | `vnclog` program reference | recording proxy options, `--capture-raw`, `--one-shot`, `--file-per-client` |
| `vncdo-replay.md` (new) | `vncdo-replay` program reference | server and client modes and their options |
| `mcp.md` | `vncdo-mcp` guide and reference | configuration, tools, errors, leaving a script behind; links to `vncdo.md` for the options and rules it shares |
| `capture.md` | task guide: a capture for a bug report | the steps, what the archive holds and strips; links to `vnclog.md` and `vncdo-replay.md` for flags |
| `library.md` | task guide for Python callers | `api.connect`, the one-thread rule, waits and timeouts from Python |
| `api.md` | generated API reference | mkdocstrings output, nothing hand-written |
| `upgrading.md` | what to change when upgrading | one section per release with a breaking change, one heading per change: what changed, and what a script, `.vdo` file or Python caller does about it. Links to the reference for current behaviour. |
| `CHANGELOG.md` (also `history.md`) | what changed in each release | one line per change; a breaking one is marked `[BREAKING]`, or `[WARNING]` when nothing that worked stops working, and ends "see Upgrading" instead of carrying the steps |
| `CONTRIBUTING.md` (also `docs/contributing.md`) | how to contribute | the issue-first rule for bugs and features, which issues take outside pull requests, AI disclosure, what every pull request needs. GitHub links it from the new pull request page. Development setup stays in `DEVELOP.md`. |
| `docs/llms.txt` | index and instructions for models | links to the pages above, plus the guidance only a model needs, written as instructions; no facts restated |
| `specs/architecture.md` | map of the package | each module's job, the import direction, how bytes, commands and errors flow; points at the spec that owns each subsystem |
| `specs/design-notes.md` | what to know before changing the code | rules the code relies on, traced defects not yet fixed, structure worth changing, documents that disagree with the code. An entry is deleted by the commit that fixes it. |
| `specs/*.md` | decisions and their reasons | what was chosen, what was rejected and why, measurements. Links to the docs for current behaviour rather than restating it. |

The site nav groups these into Guides (usage, mcp, library, capture),
Reference (vncdo, commands, vnclog, vncdo-replay, api), and the README,
install, upgrading, history and contributing pages around them.

## Breaking changes

A breaking change gets a one-line `[BREAKING]` changelog fragment and a
heading in `upgrading.md` under `## Unreleased`, which `make release`
renames to the version. The fragment says in one sentence what broke and
ends "see Upgrading"; the heading holds what to do, with an example where the
fix is not a one-word rename. The fragment carries no URL: a changelog line
is read in a terminal and a release note as often as on the site, and the
page's headings follow the changelog's wording closely enough to find by
eye. A removed option stays registered with its help
suppressed and exits 2 with that heading's URL, so a script using it learns
where to look rather than getting argparse's generic error.
Headings are plain text, so their anchors stay stable when the section
around them is renamed at release.

`upgrading.md` starts at 1.4.0; earlier breaks, and dropping a Python
version, which the package metadata already enforces at install time, are
left to the changelog.

## Where the split falls

- A **program** page (`vncdo.md`, `vnclog.md`, `vncdo-replay.md`) covers what
  is set when the program starts: options, environment, addresses, exit
  status, output formats.
- `commands.md` covers what runs once connected. A `.vdo` script contains
  only commands, so `commands.md` is complete for a script author. The one
  exception is `scale-down`, a command that sets a session mode: its entry
  links to `--scale-down` in `vncdo.md`.
- `usage.md` holds examples and the reasons a reader needs to choose between
  options ("use `stable` when you have no reference image"). It does not hold
  rules: a fuzz bound's meaning, a timeout's scope or an exit code goes in the
  reference, and `usage.md` links to it.
- `vncdo-mcp` is not split into a guide and a reference: its only reference
  material is its tool table and its errors, which are short. It shares
  `vncdo`'s options and rules by linking to `vncdo.md`, or by including a
  fragment.

## Reference pages are written, not generated

`--help` is a brief overview: one line per option, enough to jog the memory
of someone who has read the docs. A reference page explains each option in
full: what it does, its default, how it interacts with other options, how it
fails, and an example where one helps. The `--help` line can seed an
option's entry, but the entry is written out by hand. The two are expected to
say the same thing at different lengths, so the `--help` line is not counted
as a second home.

Rejected: generating option tables from the argparse definitions. That makes
`--help` the documentation, and keeps every entry at the length of a help
line.

## `llms.txt` is an index, not a copy

`llms.txt` follows the llmstxt.org shape: a summary, then sections of links.
Beyond the links it holds only instructions a model needs and a human reader
does not, each one phrased as what to do, with a link to where the rule is
documented:

- prefer `vncdo-mcp` when MCP servers can be configured; otherwise use `vncdo`;
- give every pointer action its position, since each `vncdo` call is a new
  connection;
- pass the password in `VNCDOTOOL_PASSWORD`, not `-p`;
- branch on the exit status's group;
- use the same `--scale-down` on every call, or set it in the environment;
- write the `.vdo` script as you go, and `move` before capturing a reference
  image.

It explains none of these. How the exit status is grouped, what scaling
does and why a reference needs a `move` are on the reference pages.

This reverses #617's choice to keep `llms.txt` as the one deliberate
compressed copy, and it changes the reason `specs/agent-friendly.md` gives
for rejecting a skill (item 8): `llms.txt` no longer carries the contract by
itself. The risk is an agent that reads `llms.txt` but does not follow its
links. The eval suite under `evals/` measures exactly that, so the new
`llms.txt` is checked against the current one before it replaces it.

## Shared fragments

`docs/snippets/` holds facts that two pages both need on the page itself:
the server address forms (in `vncdo.md` and `library.md`) and the
`--scale-down` rule (in `vncdo.md` and `mcp.md`). The exit-status table is
not one: `mcp.md` links to it, since an MCP error result carries the name
and never the code. A fragment included by only one page is folded back into that
page. `mkdocs.yml` excludes `snippets/` from the build, so fragments do not
appear as pages.

The `vncdotool` console script, an alias of `vncdo`, gets one line in
`vncdo.md`, not a page of its own.

## Migration

1. Create `vncdo.md` by moving from `usage.md`: Credentials and the
   Environment, Server Addresses, Encodings, TLS, Exit Status, the rules of
   Screenshots for a Model, Machine-Readable Output, the `--cursor` table.
   Then write a full entry for every option `vncdo --help` lists, seeded from
   its help line. Today `--pixel-format` and
   `--logfile` are in no doc page, `--dialect` and `--quirk-apple-input-wait`
   are only in README (`--dialect` also in `mcp.md`), and `--delay`, `--warp` and `--force-caps` are only mentioned in
   passing in `commands.md`.
2. Shrink `usage.md` to examples that link to `vncdo.md` and `commands.md`.
3. Create `vnclog.md` and `vncdo-replay.md` from `usage.md`'s Creating
   Scripts section and `capture.md`'s flags; `capture.md` keeps the steps.
4. Point `mcp.md`, `library.md` and the snippets at the new homes, and fold
   any fragment that ends up with a single includer back into its page.
5. Rework the nav.
6. Rewrite `llms.txt` as an index with instructions, run the evals against
   it and against the current one, and update item 8 of
   `specs/agent-friendly.md`.
7. Add a short "one home per fact" convention to the repo CLAUDE.md that
   points at this spec.

## Known disagreement to settle separately

README lists TightVNC on Windows as supported, but `usage.md` and the specs
say the Tight security type, which TightVNC asks for before VNC auth, is not
implemented. One of them is wrong. Only a run against the server can say
which, so it is not part of this restructure.
