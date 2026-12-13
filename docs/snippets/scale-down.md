The screen is shrunk by a whole scale factor N, chosen by the
`--scale-down` value:

- `WxH` picks the smallest N that fits the screen inside W by H; `auto` is
  `1920x1080`. A desktop already inside the box is left alone.
- `N` uses N as given: each side becomes 1/N of the screen's, so `2`
  halves it and `1` is native. Fractions, such as `1.5`, are refused.

Every coordinate is then in the shrunk image's pixels, and so is the
pointer. A point maps to the centre of its N by N block on the server, so a
click lands where the model saw it.
