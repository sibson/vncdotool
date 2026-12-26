A server address is one of:

- `HOST`, port 5900;
- `HOST:DISPLAY`, port 5900 plus DISPLAY, so `localhost:3` is port 5903;
- `HOST::PORT`, two colons, so `myvncserver.com::5902` is port 5902;
- an IPv6 address in brackets, `[::1]:3`;
- the path of a Unix socket;
- a `vnc://[USER][:PASSWORD]@HOST[:PORT]` URL, as Tart and lume print one.
  One colon here is a port, not a display: `vnc://localhost:5903`.
  Percent-encode special characters in the username and password;
- a `ws://` or `wss://` URL, as QEMU, Selenoid, noVNC and Proxmox publish
  one. Keep any path and query: they name the session. `wss://` always
  verifies the certificate; point `SSL_CERT_FILE` at a private CA to trust
  one. A login, `wss://USER:PASSWORD@HOST/PATH`, goes to the web server or
  proxy as HTTP Basic authentication, not to the VNC server. Percent-encode
  special characters in it, and prefer `wss://`: `ws://` sends it unencrypted.
