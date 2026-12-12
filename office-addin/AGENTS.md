<!-- TODO: needs human review -->

# Agent instructions for the PowerPoint add-in

- `src/core/` is the same whichever app a presentation is in:
  tags, values, tables, figures, the hub client, and syncing.
  Nothing there imports Office.js, so a Google Slides host can use it.
- `src/powerpoint/` implements `PresentationHost` with Office.js.
- `src/taskpane/` is the UI.
- Links and values must read and render exactly as the Python side does,
  in `calkit/presentations.py` and `calkit/pptx.py`.
  Change both together, and port the Python tests' cases.
  `src/core/format-cases.json` is written by `scripts/format-cases.py`,
  from Python's own `format()`.
- Links are written as the first line of a shape's alt text description,
  never its title, which LibreOffice drops on save.
  Titles that are tags are still read, e.g., from Google Slides.
- Run `npm run check` and `npm test` before committing.
