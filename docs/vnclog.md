# vnclog

## Creating Scripts

While you can create scripts by hand it can often be a time consuming process.
To make the process easier vncdotool provides a log mode that allows a user to 
record a VNC session to a script which is playable by vncdo. vnclog act as a
man-in-the-middle to record the VNC commands you issue with a client. So your
vnclog connects to your server, and your viewer connects to vnclog

```mermaid
graph LR
    vncviewer --> vnclog --> vncserver
```

For best results be sure to set your vncviewer client to use the RAW encoding.
Others encoding may work but are not fully supported at this time.

The quickest way to get started is to run:

```
> vnclog --viewer vncviewer keylog.vdo
```

For more control you can launch the viewer separately but be sure to connect
to the correct ports:

```
> vnclog keylog.vdo
> vncviewer localhost:2  # do something and then exit viewer
> vncdo keylog.vdo
```

By running with --file-per-client, vnclog creates a new file for every
client connection and records each clients activity.
This can be useful for quickly recording a number of testcases.:

```
> vnclog --file-per-client --listen 6000 /tmp
> vncviewer localhost::6000
# do some stuff then exit and start new session
> vncviewer localhost::6000
# do some other stuff
> ls /tmp/*.vdo
```

`vnclog` keeps accepting connections until you stop it. Use `--one-shot`
to record a single session and exit:

```
> vnclog --one-shot --listen 6000 keylog.vdo
```

