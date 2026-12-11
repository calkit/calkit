# PowerPoint

<!-- TODO: needs human review -->

## Working with projects on this machine

Calkit's PowerPoint add-in reads projects from the hub,
and can also work with ones checked out on your machine,
through a small link Calkit runs there.
Set it up once with:

```sh
calkit office install
```

This:

- Makes a certificate for `localhost` and asks your machine to trust it,
  since the add-in can only reach the link over HTTPS.
  If the add-in's dev setup already made one,
  in `~/.office-addin-dev-certs`, that's used instead.
  On Linux, it prints how to trust it.
- Installs the add-in in PowerPoint from the hub, or from the manifest
  given with `--manifest`, which can be a path or URL.
- Starts the link, and starts it again at each login.

Restart PowerPoint afterwards.
`calkit office uninstall` undoes all of it.
To run the link yourself instead, run `calkit office link`.

The link listens on https://localhost:43117 and only answers the add-in,
i.e., pages from the hub or the add-in's dev server,
plus any origins listed, comma-separated,
in the `CALKIT_OFFICE_ORIGINS` environment variable.
For a deck open in PowerPoint that's in a project here, it lets the add-in
see which project and stages it belongs to, read the project's files,
add a stage exporting the deck to PDF, list it as a presentation,
run the pipeline, and save, as the browser extension does for Overleaf.
