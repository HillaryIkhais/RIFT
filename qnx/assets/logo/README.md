# RIFT-QNX logo

## The mark: the cracked Q

A QNX **Q** drawn as a ring — the resource manager's worker pool, waiting
in `RECEIVE` — **torn along a fault**. The lower arc is displaced along
the break, so the ring shears instead of merely opening, and the Q's tail
escapes through the gap as a signal-red shard: a worker that left the
pool when it should have stayed in reserve.

One glance carries the whole product story: *the pool broke, a worker
escaped, the reserve hit zero — and RIFT-QNX caught it in the trace.*

The mark is hand-built vector geometry (two stroked arcs plus the tail
bar), not generated imagery. It holds from a 1024 px hero down to a
32 px favicon because it is one shape, one break, one accent colour.

## Files

| File | Use |
|---|---|
| `mark-dark.svg` | Mark for dark backgrounds (white/grey ring, red tail) |
| `mark-light.svg` | Mark for light backgrounds (ink/grey ring, red tail) |
| `mark-mono.svg` | Single-colour mark (`currentColor`); the crack still reads |
| `lockup-dark.svg` / `lockup-light.svg` | Mark + wordmark + “EVIDENCE VERIFIES” |
| `mark-dark-1024.png`, `mark-light-1024.png` | Transparent PNG exports, 1024 px |
| `lockup-dark-2048.png`, `lockup-light-2048.png` | Transparent lockup PNGs, 2048 px |
| `favicon-32.png` | 32 px favicon (transparent) |
| `apple-touch-icon-180.png`, `avatar-512.png` | Mark on a dark rounded square |

Regenerate PNGs with `node render-pngs.mjs` (Chromium screenshots;
needs the Playwright `node_modules` symlinked into this folder, as in
`qnx/docs/video/film/`).

## Colour

| Token | Hex | Use |
|---|---|---|
| Ink | `#101013` | Ring (light version), wordmark on light |
| Paper | `#f5f5f2` | Ring (dark version), wordmark on dark |
| Fault grey | `#9a9fa8` (dark bg) / `#767c88` (light bg) | Displaced arc |
| Signal red | `#ff453a` | The escaping tail. Never used elsewhere in the mark |

## Rules

- **Clear space:** at least the width of the red tail on every side.
- **Minimum size:** mark 24 px, lockup 120 px wide (digital).
- **Never** close the crack, recolour the tail, rotate the mark, add
  gradients/shadows/outlines, or detach the tail further than shipped.
- On busy imagery, place the mark inside its dark tile (`avatar-512`
  treatment) rather than directly on the image.

## Type

Wordmark: a heavy grotesque (Helvetica/Arial 800 in the SVGs), letterspaced
slightly, hyphen in signal red. Descriptor: monospace, letterspaced,
“EVIDENCE VERIFIES”.
