# gen-center: conventions for changes

## Buttons (panel/static)

- The bare `button` style (panel/static/css/base.css) is the big filled one: full width, 15px padding. Only Generate
  and Sign in use it. Never leave a new button on it.
- A new button starts from `.btn`, the small outlined pill (base.css), as Close and Settings' actions look:
  - `class="btn"` for an ordinary action, `class="btn primary"` for the one action a box is for (filled accent),
    `class="btn danger"` for deleting (red text; confirmTap turns it red while it waits for its second tap).
  - Icon-only buttons use `.icon-btn`; a dialog's closing button uses `.panel-close`.
- Don't give a button its own width, padding or font size in a component's CSS; place it (gap, alignment) only.
- Before adding a style, look for one already doing the job (`grep` the css/ folder) and reuse it.

## Videos

- No `<video>` preloads (`preload="none"`, a `poster` for its picture): videos loading hold the browser's
  connections and stall the status (tests/page_check.cjs checks this).

