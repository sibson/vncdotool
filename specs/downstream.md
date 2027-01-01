# Who uses vncdotool

Read this before removing, renaming or changing the meaning of a Python name,
a `vncdo` command or an option, and when looking for real uses to write about.

The survey is GitHub code search on 2026-12-22, over public repositories:

- **From Python:** 202 repositories, 116 of them pushed to since June 2026.
- **From scripts that run `vncdo`:** 137 repositories, 101 of them pushed to
  since June. 11 are also in the Python list.

Both counts are approximate. Search returns at most 100 files for each query,
which leaves projects out. Forks, vendored copies, and documents that only show
a command are counted in.

## Projects that import it

### AI agents and benchmarks

**[trycua/cua](https://github.com/trycua/cua)** builds drivers, sandboxes and
benchmarks for agents that use a computer, and makes lume, which runs macOS
virtual machines on Apple silicon. vncdotool takes the screenshots, and
reports the screen size, for macOS sandboxes that show their screen over VNC.
- Uses `api.connect`, `api.shutdown`, `captureScreen`, `client.screen`
- Asks for `>=1.2.0`

**[showlab/macosworld](https://github.com/showlab/macosworld)** is a NeurIPS
2025 benchmark of how well agents use macOS, with tasks in 30 Mac apps and five
languages. vncdotool carries each action from the agent to a Mac on AWS, and
brings back the screenshots.
- Uses `api.connect` with `username`, `client.KEYMAP`, `client.screen`,
  `keyDown`, `mouseDown`
- Asks for `==1.2.0`

**[ltzheng/agent-studio](https://github.com/ltzheng/agent-studio)** is an ICLR
2025 toolkit for building and testing agents: an environment, tools for
recording tasks, and benchmark tasks. vncdotool supplies the live picture of the
remote desktop, refreshed in a loop.
- Uses `api.connect`, `api.shutdown`, `refreshScreen`, `client.screen`
- Asks for any version

**[mayflower/vnc-use](https://github.com/mayflower/vnc-use)** lets a Gemini or
Claude model operate any desktop that has a VNC server, and offers that as an MCP
server. vncdotool is how it sees and acts. It translates each model's key names
into ours.
- Uses `api.connect`, `captureScreen`, `mouseMove`, `mousePress`, and the
  spellings in `KEYMAP`
- Asks for `>=1.2`

**[YGao2005/proofreel](https://github.com/YGao2005/proofreel)** records a video
of a coding agent's change being used, with checks that pass or fail. For native
apps, vncdotool drives the virtual machine: it glides the pointer, types, and
saves frames.
- Uses `client.KEYMAP`, `keyDown`, `pause`, `refreshScreen`, `client.screen`,
  `client.protocol.width`, `client.timeout`
- Asks for `==1.2.0`

**[harbor-framework/terminal-bench](https://github.com/harbor-framework/terminal-bench)**
measures agents on long tasks. In `legacy-utility-triage` the agent works through
a billing queue in an old application that it can reach only over VNC, with
`vncdo` and the library installed for it.
- Edits the installed `api.py` and `client.py` by matching lines of their
  source, to add a default timeout and a `backspace` key name. A build on a
  release where those lines have moved stops with an error.
- Asks for `==1.3.0`

**[getedgehq/skills](https://github.com/getedgehq/skills)** is a catalogue of
skills for coding agents. Its `record-mac-demo` skill uses vncdotool to operate a
second Mac while a demo is recorded there.
- Uses `api`, `refreshScreen`, `client.screen`, `mouseDrag(step=20)`

### Testing and administration

**[univention/univention-corporate-server](https://github.com/univention/univention-corporate-server)**
is a Linux server product for managing identities and domains. Its tests install
the product in a virtual machine and use vncdotool to work through the installer.
Other tests run the `vncdotool` command to capture the boot screens.
- Uses `api.connect`, `api.ThreadedVNCClientProxy`, `client.VNCDoException`,
  `client.timeout`

**[trezor/trezor-user-env](https://github.com/trezor/trezor-user-env)** runs
emulated Trezor hardware wallets for the people who develop them. Its MCP server
uses vncdotool to give an agent a screenshot of the emulator.
- Uses `api.connect`, and `captureScreen` into a buffer
- Asks for any version

**[ait-testbed/attackmate](https://github.com/ait-testbed/attackmate)** replays
cyber attacks from a playbook. A playbook step can use vncdotool to press a key,
click, capture the screen, or wait for one.
- Uses `api`, `client.AuthenticationError`, `expectScreen(maxrms=)`
- Asks for any version

**[unioslo/weblogin-mac-sso-extension](https://github.com/unioslo/weblogin-mac-sso-extension)**
is the University of Oslo's single sign-on extension for macOS. Its tests use
vncdotool at the Mac login window, where AppleScript cannot drive the interface.
- Uses `api.connect`, `captureScreen`, `expectScreen(maxrms=)`
- Asks for `>=1.2`

**[mitre/Python-ESXi-Utilities](https://github.com/mitre/Python-ESXi-Utilities)**
is MITRE's library for managing virtual machines on VMware ESXi. vncdotool types
into a machine's console, captures it, and waits for a screen.
- Uses `api.connect`, `keyPress`, `keyDown`, `captureScreen`, `client.timeout`,
  `expectScreen(maxrms=)`

**[intra2net/guibot](https://github.com/intra2net/guibot)** automates desktop
interfaces by finding images and text on the screen. vncdotool is one of the
backends it can use to control a display.
- Uses `api.connect`, `client.factory.force_caps`, `refreshScreen`,
  `client.screen`, `mouseDrag(step=30)`
- Asks for `==0.12.0`

**[ponty/PyVirtualDisplay](https://github.com/ponty/PyVirtualDisplay)** starts
virtual X displays from Python. Its tests use vncdotool to check that the Xvnc
display it started can be connected to and captured.
- Uses `api.connect`, `captureScreen`, `client.timeout`

## Projects that run `vncdo`

**[any1/wayvnc](https://github.com/any1/wayvnc)** is a VNC server for Wayland
desktops. Its integration tests connect with `vncdo`, send a key and hold a
session open, so they test our client as much as their server.
- Runs `key`, `pause`, `--server`, `-v`

**[irbis-sh/zen-desktop](https://github.com/irbis-sh/zen-desktop)** is an ad
blocker for Windows, macOS and Linux. `vncdo` operates the virtual machines that
its developers, and their coding agents, test it in.
- Runs any action, always with `--force-caps`, because the VNC servers of Tart
  and QEMU ignore shift without it
- Asks for `==1.4.2`

**[mizorewww/Rayon](https://github.com/mizorewww/Rayon)** is an SSH terminal for
macOS. Its interface checks run in a lume virtual machine, and `vncdo` takes the
screenshots from outside it, which needs no screen-recording permission inside.
- Runs `capture`
- Asks for `==1.2.0`

**[sunbird-tools/sunbird](https://github.com/sunbird-tools/sunbird)** makes
plugins for Discord's own apps. Its macOS test uses `vncdo` to click through a
password dialog that cannot be answered over SSH.
- Runs `move`, `click`, `type`, `key`, `pause`

**[tcler/kiss-vm-ns](https://github.com/tcler/kiss-vm-ns)** is a command-line
tool for creating virtual machines on Linux. Its commands for reading and typing
into a guest's screen run `vncdo`.
- Runs `capture`, `key`, `keyup`, `keydown`, `type`, `--force-caps`

## Python names in use

Repositories importing each name:

| Name | Repositories |
|---|---:|
| `vncdotool.api` | 123 |
| `client.VNCDoToolClient` | 22 |
| `client.VNCDoToolFactory` | 16 |
| `client.KEYMAP` | 11 |
| `vncdotool.rfb` | 9 |
| `client.VNCDoException` | 5 |
| `api.ThreadedVNCClientProxy` | 4 |
| `api.connect`, imported by name | 3 |
| `client.AuthenticationError` | 2 |
| `loggingproxy.VNCLoggingServerFactory` | 2 |

Repositories whose vncdotool files mention each method or attribute, so an
upper bound: `captureScreen` 148, `mouseMove` 112, `keyPress` 110,
`mousePress` 85, `mouseUp` 64, `mouseDown` 61, `screen` 61, `keyUp` 51,
`keyDown` 50, `refreshScreen` 48, `paste` 20, `mouseDrag` 13,
`captureRegion` 10, `expectScreen` 8, `maxrms` 7, `expectRegion` 3.

Few of them use `expectScreen`. Most take a screenshot and leave the
comparison to something else, often a model.

## Commands and options in use

Repositories whose scripts use each one, out of the 137. Scripts that build the
command from variables are undercounted.

- **Commands:** `capture` 67, `key` 62, `type` 55, `pause` 27, `move` 24,
  `click` 22, `sleep` 8, `keydown` 5, `keyup` 4, `typefile` 3, `expect` 3,
  `paste` 2, `rcapture` 1
- **Options:** `-s` 132, `-p` 44, `--delay` 11, `-t` 8, `--server` 4,
  `--timeout` 3, `--force-caps` 3, `-u` 3, `--nocursor` 1
- **Name of the program:** `vncdo` 113, `vncdotool` 35

## Changes that reach them

| Change | Release | Reaches |
|---|---|---|
| `expectScreen` and `expectRegion` take `fuzz=`, and `maxrms=` raises `TypeError` | 2.0.0 | attackmate, weblogin-mac-sso-extension and Python-ESXi-Utilities pass `maxrms=` |
| `mouseDrag`'s `step` counts moves instead of pixels | 2.1.0 | getedgehq/skills passes `step=20` and guibot `step=30`; both still drag, in that many moves |
| `vncdo -i` is removed and exits 2 | 2.1.0 | one repository found passing it |
| Key, mouse and `paste` methods return a Deferred instead of the client | 2.1.0 | none found: no file of 182 chains a call on the result |
| `api.connect()` clients pass on only declared names | 2.1.0 | antoinefink/meguri, Pranjal2041/sandweave and hailinzeng/vnc-typer call commands of their own client class, and so does univention/vnc-automate, which univention-corporate-server's tests use; trycua/cua and Milix-M/ai-desktop-agent override the proxy's `__getattr__` |
| Type checkers read the package's annotations | 2.1.0 | mypy finds errors it could not see before in files of eight projects: the removed `maxrms=`, commands of their own client class, and values that may be `None`. hailinzeng/vnc-typer and Milix-M/ai-desktop-agent use `transport`, which mypy accepts only with mypy-zope. pyright and `mypy --strict` reject the 11 projects' `from vncdotool.client import KEYMAP`, which still runs |
| `api.connect()` with no `timeout` limits each wait on the server to 60 seconds | Unreleased | none found waiting longer without a `timeout`: most set `client.timeout` or pass `timeout=`, which replaces the default. Python-ESXi-Utilities passes its caller's number through `client.timeout`, so an `expectScreen` of more than a minute still works. terminal-bench's edit of `api.py` tests for `timeout is None`, which a missing `timeout` no longer is |

## Repeating the survey

Before a release, search for each name, command or option the release removes or
changes:

    gh api -X GET search/code -f q='"from vncdotool.client import KEYMAP"' \
        --jq '.items[] | .repository.full_name + " " + .path'

Read the matching file before counting a project: code search also returns
vendored copies, and lines that forbid or only mention vncdotool.
