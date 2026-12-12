pid$target:CoreGraphics:*Post*:entry,
pid$target:SkyLight:*Post*Event*:entry,
pid$target:IOKit:IOHIDPostEvent:entry,
pid$target:IOKit:IOHIDEventSystemClientDispatchEvent:entry
{
    printf("%d.%09d dtrace %s[%d] %s:%s\n", walltimestamp / 1000000000, walltimestamp % 1000000000,
        execname, pid, probemod, probefunc);
}
