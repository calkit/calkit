<!-- TODO: needs human review -->

# Agent instructions for the PowerPoint add-in

- `src/core/` is the same whichever app a presentation is in:
  tags, values, tables, figures, the hub client, and updating.
  Nothing there imports Office.js, so a Google Slides host can use it.
- `src/powerpoint/` implements `PresentationHost` with Office.js.
- `src/taskpane/` is the UI.
- Links and values must read and render exactly as the Python side does,
  in `calkit/presentations.py` and `calkit/pptx.py`.
  Change both together, and port the Python tests' cases.
  `src/core/format-cases.json` is written by `scripts/format-cases.py`,
  from Python's own `format()`.
- Links are written to a shape's hidden `CALKIT_COMPONENT` tag,
  never its alt text, which people read.
  Alt text titles that are links are still read, e.g., from Google Slides,
  and Calkit moves them into the tag when it saves a deck.
- See "Presentations" in `docs/dev/documents.md` for why.
- Run `npm run check` and `npm test` before committing.
