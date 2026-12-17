# /// script
# requires-python = ">=3.11"
# dependencies = ["marimo==0.26.1"]
# ///
"""Make the page the hub edits and runs marimo notebooks in the browser
with, from marimo's export of an empty notebook.

Run it with uv after changing the marimo version above:

    uv run hub/scripts/make-marimo-editor.py

It's made here rather than by the hub at runtime, since marimo depends on
newer versions of what the hub and docs pin, e.g., uvicorn, and it's the
same for every notebook.
"""

import os
import re
import subprocess
import sys
import tempfile

OUTPUT_PATH = os.path.join(
    os.path.dirname(__file__),
    "..",
    "backend",
    "app",
    "resources",
    "marimo-editor.html",
)
# Replaced with the web app's origin when the hub serves the page
FRONTEND_ORIGIN_PLACEHOLDER = "__CALKIT_FRONTEND_ORIGIN__"
CODE_MESSAGE_KIND = "calkit-marimo-code"
# Where marimo also keeps what it saves, which any page on the same origin
# could read
MARIMO_STORAGE_KEY = "marimo:file"
# Runs before marimo. marimo saves by setting the fragment, which would add
# an entry to the web app's history for each save, so Back would step
# through old saves; where the browser allows, the entry is replaced instead
RELAY_SCRIPT = """<script>
(() => {
  const setItem = Storage.prototype.setItem
  Storage.prototype.setItem = function (key, value) {
    if (key === "__STORAGE_KEY__") return
    return setItem.call(this, key, value)
  }
  try {
    localStorage.removeItem("__STORAGE_KEY__")
  } catch {}
  const post = (hash) => {
    if (window.parent === window || !hash.startsWith("#code/")) return
    window.parent.postMessage(
      { kind: "__KIND__", code: hash.slice(6) },
      "__ORIGIN__",
    )
  }
  window.navigation?.addEventListener("navigate", (event) => {
    const url = new URL(event.destination.url)
    if (
      event.hashChange &&
      event.navigationType === "push" &&
      event.cancelable &&
      url.hash.startsWith("#code/")
    ) {
      event.preventDefault()
      history.replaceState(history.state, "", url.href)
      post(url.hash)
    }
  })
  window.addEventListener("hashchange", () => post(location.hash))
})()
</script>
"""


def make_editor_html(export_html: str) -> str:
    """Turn marimo's single-file WASM export of a notebook into a page that
    edits whatever notebook its URL fragment holds, e.g.,
    ``#code/<compressed>``, as marimo's own playground takes it.

    The notebook it exports is taken out, since marimo reads that before
    the fragment. marimo writes what it saves back to the fragment, which
    the page then posts to the web app embedding it, so that can commit it,
    and keeps out of the origin's storage.
    """
    html, n_code = re.subn(
        r"<marimo-code hidden=\"\">.*?</marimo-code>", "", export_html
    )
    html, n_context = re.subn(r"\n\s*notebookCode: \".*?(?<!\\)\",", "", html)
    html, n_filename = re.subn(
        r"<marimo-filename hidden>.*?</marimo-filename>",
        "<marimo-filename hidden></marimo-filename>",
        html,
    )
    if not (n_code == n_context == n_filename == 1):
        raise ValueError("marimo's export changed; update this to match it")
    relay = (
        RELAY_SCRIPT.replace("__KIND__", CODE_MESSAGE_KIND)
        .replace("__ORIGIN__", FRONTEND_ORIGIN_PLACEHOLDER)
        .replace("__STORAGE_KEY__", MARIMO_STORAGE_KEY)
    )
    return html.replace("</head>", relay + "</head>", 1)


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp_dir:
        notebook_path = os.path.join(tmp_dir, "notebook.py")
        html_path = os.path.join(tmp_dir, "notebook.html")
        with open(notebook_path, "w") as f:
            f.write("import marimo\n\napp = marimo.App()\n")
        # The page embeds marimo's config, so none of the config on the
        # machine making it, e.g., API keys for its AI features, is read
        env = os.environ | {"HOME": tmp_dir, "XDG_CONFIG_HOME": tmp_dir}
        subprocess.run(
            [sys.executable, "-m", "marimo", "export", "html-wasm"]
            + [notebook_path, "-o", html_path, "--mode", "edit"]
            + ["--single-file", "--no-sandbox", "-f"],
            check=True,
            cwd=tmp_dir,
            env=env,
        )
        with open(html_path) as f:
            html = f.read()
    with open(OUTPUT_PATH, "w") as f:
        f.write(make_editor_html(html))
    print(f"Wrote {os.path.normpath(OUTPUT_PATH)}")


if __name__ == "__main__":
    main()
