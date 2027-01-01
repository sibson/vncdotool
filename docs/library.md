# Embedding in Python Applications

vncdotool is built with the Twisted framework, as such it best integrates with other Twisted Applications.
Rewriting your application to use Twisted may not be an option, so vncdotool provides a compatibility layer.
It uses a separate thread to run the Twisted reactor and communicates with the main program using a thread-safe Queue.

!!! note

    The compatibility layer is designed for exactly two threads: one
    application thread holding one client, and the single reactor thread
    vncdotool starts for it.
    Using clients from more than one application thread, or sharing one
    client between threads, is not supported -- see [issue #192](https://github.com/sibson/vncdotool/issues/192).

!!! note

    Call `vncdotool.api.shutdown()` once, when your application has finished
    with VNC, to stop the reactor and its worker threads cleanly.
    Leaving a client's `with` block, or calling `disconnect()`, does not stop
    the reactor: a reactor cannot be restarted, so stopping it there would
    leave the process unable to connect again.

    Skipping `shutdown()` does not keep your application from exiting -- the
    reactor and its worker threads are all daemon threads.
    Versions before 1.4.0 started those worker threads as non-daemon threads,
    and an application that did not call `shutdown()` hung at exit.

To use the synchronous API you can do the following:

```python
from vncdotool import api
client = api.connect('vncserver', password=None)
```

The first argument passed to the `api.connect` method is the VNC server to connect to.

--8<-- "docs/snippets/server-address.md"

```python
client = api.connect('myvncserver.com::5902', password=None)
```

You can then call the commands of `vncdotool.client.VNCDoToolClient` and they
will block until completion. For example:

```python
client.captureScreen('screenshot.png')
client.keyPress('enter')
client.expectScreen('login_success.png', fuzz=16)
```

What a capture does about the mouse pointer can only be set here, at
connect time: `cursor` takes a `CursorMode` or the string
[`vncdo --cursor`](vncdo.md#-cursor) takes (`none` is
`CursorMode.OMIT`):

```python
from vncdotool.cursor import CursorMode

client = api.connect('vncserver', cursor=CursorMode.LOCAL)
```

After connecting, `client.name` holds the desktop name the server declared
during the handshake, as `bytes` -- decode it yourself, e.g.
`client.name.decode()`. `client.width` and `client.height` hold the size of
the server's screen in pixels. `api.connect` returns before it has connected,
and reading any of these too early raises `AttributeError`; `client.pause(0)`
waits for the connection.

To call a command of your own `VNCDoToolClient` subclass, declare it on a proxy
with `api.blocking`:

```python
from vncdotool.client import VNCDoToolClient, VNCDoToolFactory

class Client(VNCDoToolClient):
    def doubleClick(self, button):
        return self.mousePress(button).addCallback(lambda _: self.mousePress(button))

class Factory(VNCDoToolFactory):
    protocol = Client

class Proxy(api.ThreadedVNCClientProxy):
    doubleClick = api.blocking(Client.doubleClick)

client = api.connect('vncserver', factory_class=Factory, proxy=Proxy)
client.doubleClick(1)
```

A capture can stay in memory. `captureScreen` writes to a file object as
well as a filename, and since an `io.BytesIO` has no file name for Pillow to
guess the format from, pass `format`:

```python
import io

buffer = io.BytesIO()
client.captureScreen(buffer, format="PNG")
png = buffer.getvalue()
```

To work on the screen as a PIL `Image` without encoding it, refresh the
screen and copy `client.screen`, which is `None` until the first screen
update arrives:

```python
client.refreshScreen()
assert client.screen is not None
image = client.screen.copy()
```

`client.screen` holds the server's pixels only: the pointer that
`cursor=CursorMode.LOCAL` draws into a capture is not on it.

A client from `api.connect()` gives each wait on the server 60 seconds, then
raises `TimeoutError` naming the step. To choose the limit yourself, pass
`timeout` to `api.connect()` or set `client.timeout`. Either one replaces the 60
seconds, and limits every call as a whole, a `pause` or a drag included. `None`
means no limit:

```python
client = api.connect('vncserver', timeout=300)
client = api.connect('vncserver', timeout=None)
```

The client stays usable after a call runs out of time:

```python
client.timeout = 10
try:
    client.captureScreen('screenshot.png')
except TimeoutError:
    print('Timeout when capturing screen')
```

A call that outlasts `client.timeout` raises `vncdotool.api.ProxyTimeoutError`,
a `TimeoutError`, and is cancelled in the reactor so the next call can run;
cancelling a `resizeScreen` closes the connection.

The 60 seconds are the factory's `server_timeout`, which you can set to another
number. A wait that runs out frees the connection for the next call:

```python
client.factory.server_timeout = 30
try:
    client.expectScreen('login.png')
except TimeoutError as e:
    print(e)  # expect login.png: no match within 30s
client.expectScreen('installed.png', timeout=600)
```

A factory you use without `api.connect()` has no `server_timeout`, and waits
forever. After connecting, it covers
`expectScreen`, `expectRegion`, `captureScreen`, `captureRegion`,
`refreshScreen`, `stableScreen`, `stableRegion` and `resizeScreen`. Each takes a
`timeout=` that replaces it for one call; `timeout=None` means use the factory's.
It also covers the [wait for the pointer's position](commands.md#click-button-x-y)
that the first mouse button, scroll or drag makes when no `mouseMove` came
before it. `pause` and the moves of a drag are not limited, and
`refreshScreen(incremental=True)`, which waits for the screen to change, is
limited only by its own `timeout=`. `disconnect()` raises nothing: it returns once
the limit has passed, whether or not the connection has closed.

It limits connecting and the handshake too, but `api.connect()` starts those
before it returns. Setting `client.timeout` or the factory's `server_timeout`
afterwards may come too late for them, so set it on the factory class. To connect
without a limit, pass `timeout=None`; otherwise a factory class with no
`server_timeout` gets 60 seconds.

```python
from vncdotool.client import VNCDoToolFactory

class Factory(VNCDoToolFactory):
    server_timeout = 30

client = api.connect('vnchost:display', factory_class=Factory)
```

For `stableScreen` and `stableRegion` the deadline is `seconds` plus the limit
after the call, however often a change restarts the window. A `resizeScreen`
that times out closes the connection, since the server may still resize or
refuse and nothing would tell its late answer from the next resize's.

Once the connection has dropped, every wait on the server and every key,
pointer or paste command raises `vncdotool.client.ConnectionLostError`,
including a wait already in progress.

The `vncdotool.client.VNCDoToolClient` supports the context manager protocol.

```python
with api.connect('vnchost:display') as client:
    client.captureScreen('screenshot.png')
```

The synchronous API can be used to automate the starting of a Virtual Machine or other application:

```python
vmtool.start('myvirtualmachine.img')
client = api.connect('vmaddress::5950')
client.expectScreen('booted.png')
for k in 'username':
    client.keyPress(k)
client.keyPress('enter')
for k in 'password':
    client.keyPress(k)
client.keyPress('enter')
client.expectScreen('loggedin.png')
client.disconnect()

# continue with your testing session or other work

api.shutdown()
```

## Type Checking

vncdotool ships its type annotations, so mypy, pyright and your editor check the
commands you call and their arguments.

In your own client class, both report correct calls such as
`self.transport.write(data)` as errors, as they do for any Twisted protocol. The
[mypy-zope](https://github.com/Shoobx/mypy-zope) plugin fixes that for mypy;
pyright has no equivalent.

## Incremental Refreshes

`refreshScreen()` asks the server for the whole screen and returns once all
of it has arrived. `refreshScreen(incremental=True)`, and the same flag on
`captureScreen` and `captureRegion`, asks only for what changes, and a
server need not answer that until part of the screen changes
([RFC 6143 §7.5.3](https://www.rfc-editor.org/rfc/rfc6143#section-7.5.3)).
Calls run one at a time, so on a still screen every call after it waits
too -- a `mouseMove` meant to cause the change never gets sent. Send the
input first and refresh incrementally afterwards, to pick up what it
changed; when you need an answer straight away, refresh without
`incremental`.

```python
client.mouseMove(100, 200)
client.refreshScreen(incremental=True)  # returns once the hover redraws
```
