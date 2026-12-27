# Quarto 2 WebAssembly bridge

<!-- TODO: needs human review -->

Vendored from
[quarto-dev/q2](https://github.com/quarto-dev/q2/tree/v2.0.52/ts-packages/wasm-js-bridge/src)
at v2.0.52 (MIT; see `src/vendor/quarto/LICENSE`),
unchanged.
Quarto 2's WebAssembly glue in `src/vendor/quarto` imports these by the
absolute path `/src/wasm-js-bridge/`, which Vite resolves from the project
root, so they have to live here.
Update them with the glue when the pinned version in
`scripts/download-quarto-wasm.sh` changes.
