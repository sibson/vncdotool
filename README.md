[![PyPi Package](https://img.shields.io/pypi/v/vncdotool)](https://pypi.org/project/vncdotool/)
[![Python Versions](https://img.shields.io/pypi/pyversions/vncdotool.svg)](https://pypi.python.org/pypi/vncdotool)
[![Actions Status](https://github.com/sibson/vncdotool/actions/workflows/ci.yml/badge.svg)](https://github.com/sibson/vncdotool/actions)
[![Coverage](https://codecov.io/gh/sibson/vncdotool/branch/main/graph/badge.svg)](https://app.codecov.io/gh/sibson/vncdotool)
[![ReadTheDocs](https://readthedocs.org/projects/vncdotool/badge/?version=latest&style=flat)](https://vncdotool.readthedocs.io/en/latest/)

<!-- --8<-- [start:body] -->
# vncdotool

vncdotool is a VNC client, CLI and Python library for automation, testing and
AI computer-use agents. It types, clicks, takes screenshots and waits for the
screen on any machine with a VNC server: virtual machines, remote desktops,
hypervisor consoles, hardware devices.

- Screenshots hold what the server drew, without the mouse pointer.
- An MCP server, `vncdo-mcp`, gives an agent one session that stays open.
- A session can be saved as a `.vdo` script and replayed in CI.
- Every change is tested against the servers under
  [Server Support](#server-support);
  please report any problems you have.

## Quick Start

To use vncdotool you need a VNC server.
Most virtualization products include one, or use RealVNC, TightVNC, or clone your Desktop using x11vnc.

Once, you have a server running you can install vncdotool from pypi:

```
pip install vncdotool
```

and then send a message to the vncserver with:

```
vncdo -s vncserver type "hello world"
```

To give an AI agent the machine over MCP instead, start the
[MCP server](https://vncdotool.readthedocs.io/en/latest/mcp/) from your agent's
configuration:

```
uvx --from 'vncdotool[mcp]' vncdo-mcp -s vncserver
```

<!-- mcp-name: io.github.sibson/vncdotool -->

The `vncserver` argument needs to be in the format `address[:display|::port]`. For example:

```
# connect to 192.168.1.1 on default port 5900
vncdo -s 192.168.1.1 type "hello world"

# connect to localhost on display :3 (port 5903)
vncdo -s localhost:3 type "hello world"

# connect to myvncserver.com on port 5902 (two colons needed)
vncdo -s myvncserver.com::5902 type "hello world"

# connect via IPv6 to localhost on display :3 (port 5903)
vncdo -s '[::1]:3' type "hello IPv6"
#         ^   ^ mind those square brackets around the IPv6 address
```

You can also take a screen capture with:

```
vncdo -s vncserver capture screen.png
```

See [Installation](https://vncdotool.readthedocs.io/en/latest/install/) and [Usage](https://vncdotool.readthedocs.io/en/latest/usage/) for the rest.

## Server Support

vncdotool speaks standard RFB and works with far more servers than we test.
This says what we have evidence for, not what works.

**Supported** — all basic function known to work, regression tested on every
pull request: [TigerVNC](https://tigervnc.org),
[x11vnc](https://github.com/LibVNC/x11vnc),
[wayvnc](https://github.com/any1/wayvnc),
[LibVNCServer](https://libvnc.github.io), [QEMU](https://qemu.org)'s built-in
server, [Selenoid](https://aerokube.com/selenoid/).

**Supported on their own OS** — the same journey, but only on the pull
requests that touch code able to affect it, since these servers need a
Windows, macOS or KVM runner: UltraVNC, TightVNC and TigerVNC on Windows,
QEMU/KVM on Linux, and Apple Screen Sharing on macOS for connect, auth and
input. Screen Sharing drops input for a few seconds after it starts
sending the screen, so `vncdo` asks for the screen at connect and waits
`--quirk-apple-input-wait` seconds (3; 0 skips it) before running any
command. Screen
Sharing's rendering is checked by
hand rather than in CI: a hosted macOS runner has no attached display, so
its captures come back near-solid whatever the client does.

**Compatible** — a user reported it working, or we ran the compatibility suite
against it once. Not tracked by CI, so it ages. Nothing listed yet.

**Broken** — we tried it and it does not work:
[KasmVNC](https://kasmweb.com/kasmvnc). Connecting, key input and capture
work; any pointer event stops the server answering, and it drops the
connection twenty seconds later. KasmVNC states that it has left the RFB
specification and does not support VNC client applications, so expect no
fix. `vncdo --dialect kasmvnc` sends the eleven-byte pointer event its
server reads instead of RFB's six, which keeps the session alive and moves
the pointer; a button press reaches the X server, but has not been seen to
reach an application.

**TBD** — no data gathered: RealVNC, TurboVNC, PiKVM, and everything
else. It should work; we make no claim. A report either way is welcome, and is
how a server moves up.

How the servers are tested is in `specs/testing-framework.md`; the fleet
itself is `tests/servers/docker-compose.yml`.

## Feedback

If you need help getting VNCDoTool working try the community at [Stackoverflow](https://stackoverflow.com/questions/ask?tags=vncdotool).

Patches, and ideas for improvements are welcome and appreciated, via [GitHub](http://github.com/sibson/vncdotool) issues.
If you are reporting a bug or issue please include the version of both vncdotool
and the VNC server you are using it with.

## Acknowledgements

Thanks to Chris Liechti, techtonik and Todd Whiteman for developing the RFB
and DES implementations used by vncdotool.
Also, to the [rfbproto](https://github.com/rfbproto/rfbproto) project for maintaining the community RFB specification.
<!-- --8<-- [end:body] -->
