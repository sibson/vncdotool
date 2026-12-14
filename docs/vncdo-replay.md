# vncdo-replay

## Client Mode

Trailing arguments are `vncdo` commands appended to the recorded ones, so
this replays the session and then takes a screenshot of where it ended up:

```
vncdo-replay ./my-bug-capture.zip capture screen.png
```

## Server Mode

### Waiting for the client

The handshake is a conversation: the client replies partway through, and what
it says next depends on what it was sent. So it goes out a step at a time,
against the client's real replies, using the same handshake grammar the
capture side uses -- which is what keeps the two from drifting apart.

`meta.json` also records the protocol version the original session
negotiated, and `--server` holds the client to it: a client whose version
reply differs from the recorded one is refused, with an error, and the
connection closed. An archive with no `meta.json` is served best-effort,
without that check.

Past ServerInit the recorded framebuffer waits for the client's first
FramebufferUpdateRequest. A capture holds one finite recording of the screen,
so those bytes get exactly one chance to be useful: sent before the client
asked, they go past a client that asks a moment later, which then waits
forever for an update it already missed.

Once the recording runs out the connection is left open. The original server
hung up because its client did, and hanging up here instead would cut short
whatever the live client is still doing with the bytes it has.

If the client goes quiet, `--server` warns rather than sitting silent;
`--client-timeout 0` turns that warning off.

### What replay cannot reproduce

A capture is a recording, not a server. It answers the questions the original
session happened to ask, and nothing else: scroll somewhere the original
never scrolled and there are no bytes for it.

A `--capture-raw-unsafe` archive keeps its original handshake, so it is
served verbatim and only suits a client configured the way the original one
was -- the same password, the same security type. Client mode takes `-p
PASSWORD` for exactly this case, when the preserved handshake demands one.
It also replays whatever credentials that exchange carried, which is why
`--server` binds to `127.0.0.1`. Pass `--bind` only for a capture you
know carries nothing sensitive.

Pacing still needs a grammar for the archive's auth type. One negotiating
`tight`, `vencrypt`, `rsa-aes`, or MS-Logon can't be paced against the
client's replies, so `--server` falls back to serving it unpaced, with a
warning.

