# Security Handlers

`vncdotool/security/` holds one `SecurityHandler` per RFB security type
(RFC 6143 section 7.2). `ARCHITECTURE.md` places the package in the
handshake; this page owns the contract a handler meets and why it has that
shape.

## Selection and dispatch

`security.HANDLERS` maps each `AuthTypes` member to its handler class, built
from the class tuple in `security/__init__.py` and keyed by each class's
`SECURITY_TYPE`. `RFBClient.SUPPORTED_AUTHS` is the registry's key set, so
registering a handler is also what makes the client offer to speak it.
`security.for_connection()` gives each `RFBClient` its own instances, held
in `_security`.

The security type is settled before a handler runs:

- From RFB 3.7, `_handleSecurityTypes` intersects the server's list with
  `SUPPORTED_AUTHS`, writes the numerically largest, and calls
  `_startSecurity`.
- On 3.3, `_handleAuth` reads the type the server dictates and calls
  `_startSecurity` without writing anything. `AuthTypes.INVALID` there is a
  connection failure, not a security type, and goes to `_handleConnFailed`.

`_startSecurity` hands `handler.handle(self)` to `RFBClient._pump` with
`_finishSecurity` as `on_done`, `_SECURITY_ERRORS` as the error set and
"negotiate" as the verb. `_finishSecurity(True)` sends ClientInit
(`_doClientInitialization`); `False` does nothing further.

## The contract

```python
class SecurityHandler:
    SECURITY_TYPE: ClassVar[AuthTypes]

    def handle(self, client: Any) -> Generator[int, bytes, bool]: ...
```

**What it yields.** A byte count; `_pump` resumes the generator with exactly
that many bytes, waiting across reads if it must. A handler never sees the
transport's read side or a partial read. This is the same pump that drives
decoders and message handlers.

**Reads are sequenced, writes are not.** The generator suspends only to
read. Writes (`client.transport.write`) are ordinary side effects made
whenever the handler likes, including from code it does not control. That
is what lets VNC authentication keep its published API: `vncRequestPassword`
may call `sendPassword` synchronously or long after it returns (a subclass
is invited to), so the handler stores the challenge, calls
`vncRequestPassword()`, and goes straight on to read the SecurityResult. It
never yields for the password.

**What it returns.** Whether the connection proceeds to initialisation.
Unlike a message handler, a security handler has something to say when it
finishes: on failure the client must not send ClientInit. The bool carries
that without a flag on the client, without routing a rejected password
through `abortConnection`, and without giving handlers
`_doClientInitialization`.

**How it fails.** Three ways, each reaching the user differently:

| Case | Mechanism | Becomes |
|---|---|---|
| server rejects the credentials | `security_result` returns False | `vncAuthFailed`, then `loseConnection` |
| negotiation cannot proceed (bad version, no usable subtype, refused ack) | raise `security.SecurityError`; a `struct.error` from an unpack is caught the same way | `_pump` closes the generator and calls `abortConnection("cannot negotiate the <type> security type: ...")` |
| TLS handshake fails after `startTLS` | `_tls_handshake_pending` still set at `connectionLost` | `vncProtocolError` naming the subtype and the certificate flags |

Anything else a handler raises escapes `_pump`, so a handler that can fail
on server data raises `SecurityError`.

### `security_result`

`security.security_result(client)` is the SecurityResult tail (RFC 6143
section 7.1.3) as a generator handlers `yield from` wherever the protocol
says one follows. It reads the 4-byte result and returns True on 0. On 1
or 2 it reports the failure through `client.vncAuthFailed` (a fixed string
before 3.8; from 3.8 the server's length-prefixed reason, bounded by
`client.requirePayload` before it is read), closes the transport, and
returns False. Any other value is logged and the transport closed, without
`vncAuthFailed`.

Whether a SecurityResult follows is a per-type protocol rule, so it lives in
the handler: `NoneHandler` returns True at once below 3.8 and composes
`security_result` from 3.8; every other handler always composes it.

## Client state handlers touch

A handler's own state is generator locals (`DiffieHellmanHandler` keeps the
DH generator, key length, modulus and server key that way), so an instance
holds nothing between connections. What crosses into the client:

| Reads | |
|---|---|
| `client._version` | negotiated RFB version; decides None's SecurityResult and the 3.8 reason string |
| `client.factory.username`, `.password` | credentials, after `requestCredentials` has filled any gaps |
| `client.factory.tls_hostname`, `.tls_ca_certs`, `.tls_allow_unverified` | VeNCrypt's `TLSPolicy` |
| `client._packet` | VeNCrypt checks it is empty before `startTLS` |

| Writes | |
|---|---|
| `client._challenge` | the 16-byte VNC challenge, read later by `sendPassword` |
| `client._vencrypt_subtype` | the chosen subtype, named in the TLS-failure message |
| `client._tls_handshake_pending` | set before `startTLS`; `dataReceived` clears it on the first decrypted bytes |

| Calls | |
|---|---|
| `vncRequestPassword()` | VNC authentication and VeNCrypt's VNC subtypes |
| `requestCredentials(username=...)` | ARD and VeNCrypt's Plain subtypes; may prompt |
| `vncAuthFailed(reason)` | from `security_result` only |
| `requirePayload(n)` | bounds a server-declared length before reading it |
| `transport.write`, `.loseConnection`, `.startTLS` | |

`_challenge` stays on the client rather than in a local because
`sendPassword` is published and may run after the handler that read the
challenge has returned; nothing reachable from the client can see a
handler's locals. `vncRequestPassword`, `sendPassword`,
`requestCredentials` and `vncAuthFailed` are public methods subclasses
override (`docs/upgrading.md` covers `requestCredentials`), so their signatures
and timing are part of the contract.

## VeNCrypt

VeNCrypt (19) is split by concern:

- `security.VeNCryptHandler` does the wire exchange: version (0.2 only),
  subtype list, the client's choice and its ack, then the inner
  authentication and `security_result`.
- `vncdotool/vencrypt.py` holds the policy and knows nothing of the wire:
  `PREFERENCE` orders subtypes most protected first, `unusable` says why one
  is refused, `choose` picks the first usable one given a `TLSPolicy` and
  `Credentials`, `refusal` builds the `SecurityError` text, and
  `client_options` builds the TLS context.
- The upgrade is `transport.startTLS(options)` on the live connection; every
  later yield is satisfied with decrypted bytes.

The handler first chooses with the credentials it has, then again as if
both were present, so a subtype needing a password is still picked when
`requestCredentials` can prompt for it. Bytes already buffered when
`startTLS` is called would have bypassed TLS, so the handler refuses rather
than read them.

Every TLS-backed None, VNC and Plain subtype is implemented. Bare Plain is
refused by design, since it sends the password in the clear; SASL and Ident
are not implemented. An X509 certificate is verified against the address
dialled, which a Unix socket or a WebSocket URL does not record, so there it
is refused without `--tls-insecure-skip-verify`.

## Adding a security type

1. Add the type's number to `AuthTypes` in `vncdotool/const.py` if it is
   not there.
2. Write a `SecurityHandler` subclass in its own module under
   `vncdotool/security/`, with `SECURITY_TYPE` set and `handle` yielding
   reads, writing replies, and ending in `yield from security_result(client)`
   unless the protocol sends none.
3. Raise `SecurityError` for anything the server sends that makes the
   exchange impossible; keep per-connection state in locals.
4. Add the class to the tuple in `security/__init__.py`. That also adds the
   type to `SUPPORTED_AUTHS`, and from 3.7 the client prefers the
   numerically largest common type, so check which existing type it now
   outranks.
5. Unit tests in `tests/unit/test_security.py`, driving the generator
   directly with `send()` and a `mock.Mock()` client (its `drive` helper),
   including a failure path. Handshake behaviour through `RFBClient` with a
   mocked transport goes in `tests/unit/test_rfb.py`; policy with no wire in
   it, as for VeNCrypt, gets its own file like `tests/unit/test_vencrypt.py`.
6. If a server in `tests/servers/docker-compose.yml` speaks the type, a
   functional scenario against it. ARD has none, which is why its unit
   tests check the exchange against an independent server-side computation.
