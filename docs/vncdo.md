# vncdo

`vncdo` connects to one VNC server and runs the [commands](commands.md) it is
given. This page covers what is set when it starts. [Usage](usage.md) shows
it at work.

## Machine-Readable Output

`--json` prints one JSON object on stdout when the run ends, whether it
succeeded or not, for a script or an agent to parse instead of reading
stderr:

```
> vncdo --json move 640 400 capture s.png
{"exit_status": 0,
 "desktop": {"name": "x11", "width": 1280, "height": 800, "scale_factor": 1},
 "pointer": {"x": 640, "y": 400},
 "captures": [{"path": "s.png", "width": 1280, "height": 800}],
 "error": null}
```

The object is printed on one line; it is wrapped here.

- `exit_status` is the process's own [exit status](usage.md#exit-status).
- `desktop` is the desktop's name, its size in the server's pixels, and the
  `--scale-down` factor in force. It is null when the connection never
  completed.
- `pointer` is the client's own idea of the pointer's position, in the
  same pixels as the commands' coordinates. It is null when `desktop` is.
- `captures` lists every file written, with the size written.
- `error` is null on success. On failure it is `{"kind", "message",
  "command"}`: `kind` is the exit status's name, `message` what stderr
  says, and `command` the command that failed, written back as a shell
  would quote it (`expect done.png 5`), or null when none had started. A
  failing `type` gives the length of its text rather than the text, which
  may be a password.

A usage error found once the options are read, such as an unknown command,
still prints the object, with `kind` `USAGE`. One in the options
themselves, such as an unknown option, exits 2 with stdout empty, since
`--json` was not yet known.

With `--json` the `pointer` command prints nothing of its own; its answer is
in the object. Without `--json`, `vncdo` prints nothing on stdout but what
`pointer` asks for.
