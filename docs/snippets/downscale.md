`--downscale WxH` shrinks the screen to fit inside W by H, keeping its
shape: a 2560x1440 desktop under `1920x1080` becomes 1920x1080, and a
3440x1440 one under `1280x800` becomes 1280x535. A desktop already inside
W by H is left alone, and `off` never shrinks. The server's desktop does not
change.

Every coordinate is then in the shrunk image's pixels, and so is the
pointer. A point maps to the centre of the area it covers on the server, so
a click lands where the model saw it.
