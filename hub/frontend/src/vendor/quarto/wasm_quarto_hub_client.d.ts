/* tslint:disable */
/* eslint-disable */

/**
 * JS-interop user-grammar provider. JS constructs one of these via
 * `new JsUserGrammars()`, registers highlight callbacks per language
 * class via `register(class, fn)`, and hands the handle to
 * `render_qmd` (or the test-only `quarto_highlight_with_user_for_test`).
 *
 * The registered callback has signature
 *   `(class: string, source: string) => string | null | undefined`
 * where the return value is either the JSON triple-array encoding
 * expected in `data-hl-spans` or a nullish value meaning "no spans to
 * emit for this input" (maps to `Ok(None)` on the Rust side).
 */
export class JsUserGrammars {
    free(): void;
    [Symbol.dispose](): void;
    constructor();
    /**
     * Register a highlight callback for a given language class. If a
     * callback was already registered for `language_class`, it is
     * replaced — this matches the "user grammar wins on collision"
     * semantics of the native loader.
     */
    register(language_class: string, highlight_fn: Function): void;
}

/**
 * Splice a pure replacement subtree into the untransformed AST at the
 * destination block and produce new QMD.
 *
 * This is the backend half of the editable-preview write-back path.  The
 * frontend holds `untransformedAst` from the last render (Phase 1), resolves
 * the edited node's pool-id to a `SourceInfo` value, calls
 * `parse_qmd_content(newText)` to obtain a pure replacement subtree, and
 * passes all three to this function.
 *
 * # Arguments
 * * `content`                       — original QMD source text
 * * `untransformed_ast_json`        — the render's own pre-pipeline AST JSON
 * * `destination_source_info_json`  — JSON-serialized `SourceInfo` VALUE of
 *                                     the edited node (not a bare pool id)
 * * `modified_subtree_json`         — full Pandoc JSON of replacement block(s)
 *
 * # Returns
 * `{ "success": true, "qmd": "..." }` or `{ "success": false, "error": "..." }`
 */
export function apply_node_edit(content: string, untransformed_ast_json: string, destination_source_info_json: string, modified_subtree_json: string): string;

/**
 * Convert a Pandoc JSON AST back to QMD source text.
 *
 * This is the WASM equivalent of `pampa -f json -t qmd`.
 *
 * # Arguments
 * * `ast_json` - JSON-serialized Pandoc AST (as produced by `parse_qmd_content`)
 *
 * # Returns
 * JSON: `{ "success": true, "qmd": "<qmd-text>" }`
 * or `{ "success": false, "error": "..." }`
 */
export function ast_to_qmd(ast_json: string): string;

/**
 * Turn a failed import run into Q-24 diagnostics. JSON `{ diagnostics }`. `kind` is the
 * host's `RunFailureKind`; `status` is `null` when pandoc didn't exit (crash, timeout).
 */
export function classify_import_failure(kind: string, status: number | null | undefined, stderr: string): string;

/**
 * Classify a finished pandoc run. Returns JSON
 * `{ success, diagnostics }`: on a zero exit the `Q-11-1` warnings found on
 * stderr; otherwise the `Q-20-3` error carrying `json_path` (the request's
 * virtual input path, not claimed to be retained) and the stderr verbatim.
 * `status` is a description such as `"exit status: 64"`.
 */
export function classify_pandoc_completion(stage_name: string, success: boolean, status: string, stderr: string, json_path: string): string;

/**
 * Compile default Bootstrap CSS (no theme customization).
 *
 * Use this when you need basic Bootstrap styling without any Bootswatch theme.
 * This is what gets used when no theme is specified in the document.
 *
 * # Arguments
 * * `minified` - Whether to produce minified output
 *
 * # Returns
 * JSON: `{ "success": true, "css": "..." }` or `{ "success": false, "error": "..." }`
 *
 * # Example
 * ```javascript
 * const result = JSON.parse(await compile_default_bootstrap_css(true));
 * if (result.success) {
 *     applyThemeCSS(result.css);
 * }
 * ```
 */
export function compile_default_bootstrap_css(minified: boolean): Promise<string>;

/**
 * Compile SCSS to CSS.
 *
 * This function compiles SCSS source code to CSS using dart-sass (via the JS bridge).
 * The result can be cached by the JavaScript caller to avoid recompilation.
 *
 * # Arguments
 * * `scss` - The SCSS source code to compile
 * * `minified` - Whether to produce minified output
 * * `load_paths_json` - JSON array of additional load paths for @use/@import resolution
 *
 * # Returns
 * JSON: `{ "success": true, "css": "..." }` or `{ "success": false, "error": "..." }`
 *
 * # Example
 * ```javascript
 * const result = JSON.parse(await compile_scss(
 *     "$primary: blue; .btn { color: $primary; }",
 *     false,
 *     '["/__quarto_resources__/bootstrap/scss"]'
 * ));
 * if (result.success) {
 *     console.log("Compiled CSS:", result.css);
 * } else {
 *     console.error("Compilation failed:", result.error);
 * }
 * ```
 */
export function compile_scss(scss: string, minified: boolean, load_paths_json: string): Promise<string>;

/**
 * Compile SCSS with default Bootstrap load paths.
 *
 * Convenience function that automatically includes the embedded Bootstrap SCSS
 * in the load paths. Use this when compiling SCSS that depends on Bootstrap.
 *
 * # Arguments
 * * `scss` - The SCSS source code to compile
 * * `minified` - Whether to produce minified output
 *
 * # Returns
 * JSON: `{ "success": true, "css": "..." }` or `{ "success": false, "error": "..." }`
 */
export function compile_scss_with_bootstrap(scss: string, minified: boolean): Promise<string>;

/**
 * Compile CSS for a specific theme name.
 *
 * Convenience function for compiling a single built-in Bootswatch theme.
 * Use this when you know the exact theme name (e.g., from a UI selection).
 *
 * # Arguments
 * * `theme_name` - The Bootswatch theme name (e.g., "cosmo", "darkly", "flatly")
 * * `minified` - Whether to produce minified output
 *
 * # Returns
 * JSON: `{ "success": true, "css": "..." }` or `{ "success": false, "error": "..." }`
 *
 * # Example
 * ```javascript
 * const result = JSON.parse(await compile_theme_css_by_name("cosmo", true));
 * if (result.success) {
 *     applyThemeCSS(result.css);
 * }
 * ```
 */
export function compile_theme_css_by_name(theme_name: string, minified: boolean): Promise<string>;

/**
 * Create a new Quarto project.
 *
 * Creates a project scaffold based on the selected choice and title.
 * Returns a list of files with their paths and contents.
 *
 * For text files, content is returned as a UTF-8 string.
 * For binary files, content is returned as a base64-encoded string.
 *
 * # Arguments
 * * `choice_id` - The project choice ID (from get_project_choices)
 * * `title` - The project title (used in _quarto.yml and document titles)
 *
 * # Returns
 * JSON: `{ "success": true, "files": [...] }` or `{ "success": false, "error": "..." }`
 *
 * # Example
 * ```javascript
 * const response = JSON.parse(create_project("website", "My Website"));
 * if (response.success) {
 *     for (const file of response.files) {
 *         if (file.content_type === "text") {
 *             await createTextDocument(file.path, file.content);
 *         } else {
 *             const bytes = base64ToUint8Array(file.content);
 *             await createBinaryDocument(file.path, bytes, file.mime_type);
 *         }
 *     }
 * }
 * ```
 */
export function create_project(choice_id: string, title: string): string;

/**
 * Turn pandoc's JSON into qmd. JSON `{ success, diagnostics, qmd?, media_plan? }` with
 * `media_plan: [{ pandoc_path, project_path }]`. `target_qmd_path` and every
 * `project_path` are project-relative, `/`-separated, with no leading slash.
 * `media_manifest_json` is the interface-2 manifest. `format` is the pandoc reader name
 * `prepare_import` returned; it is optional and only `pptx` changes the output (I6).
 * A fatal error (Q-24-12) is `success: false` with no `qmd`.
 */
export function finish_import(json_text: string, stderr: string, target_qmd_path: string, media_manifest_json: string, format?: string | null): string;

/**
 * Get a built-in template as a JSON bundle.
 *
 * # Arguments
 * * `name` - Template name ("html5" or "plain")
 *
 * # Returns
 * Template bundle JSON or `{ "error": "..." }`
 */
export function get_builtin_template(name: string): string;

/**
 * JSON `{ formats: [{ id, label, extensions, mime_types }], max_source_bytes }`: the formats
 * the importer reads and the source size cap. The single source for the picker's `accept`
 * filter, drop interception and the size check (I19); TS keeps no copy.
 */
export function get_import_formats(): string;

/**
 * JSON `{ formats: [{ key, label, extension, mime, available, hidden }] }`:
 * the formats pandoc.wasm can produce, in menu order (D8). `hidden` rows are
 * accepted by `render_pandoc_request` but not offered (none today; `pdf` was, until H8).
 */
export function get_pandoc_formats(): string;

/**
 * `{ share_tree_version, files: [{ path, bytes: Uint8Array }] }`, paths
 * relative to `request.share_tree_path`.
 */
export function get_pandoc_share_tree(): any;

/**
 * SHA-256 identifying the share tree (`request.share_tree_version`). The
 * host re-reads [`get_pandoc_share_tree`] only when this changes.
 */
export function get_pandoc_share_tree_version(): string;

/**
 * Get available project choices for the Create Project UI.
 *
 * Returns a list of project types that can be created. Each choice has
 * an id, display name, and description suitable for showing in a dropdown
 * or selection list.
 *
 * # Returns
 * JSON: `{ "success": true, "choices": [{ "id": "website", "name": "Website", "description": "..." }, ...] }`
 *
 * # Example
 * ```javascript
 * const response = JSON.parse(get_project_choices());
 * // Show choices in a dropdown
 * response.choices.forEach(choice => {
 *     dropdown.addOption(choice.id, choice.name);
 * });
 * ```
 */
export function get_project_choices(): string;

/**
 * `{ typst_assets_version, files: [{ path, bytes: Uint8Array }] }`: the
 * vendored typst packages and Font Awesome fonts, paths relative to a
 * package-cache root (`packages/preview/<name>/<version>/...`) and a font
 * directory (`fonts/...`).
 */
export function get_typst_assets(): any;

/**
 * SHA-256 identifying the typst assets (`get_typst_assets`). Separate from
 * the pandoc share tree: only a PDF compile reads them.
 */
export function get_typst_assets_version(): string;

/**
 * Incrementally write a modified AST back to QMD, preserving unchanged
 * portions of the original source text verbatim.
 *
 * Deserializes the caller-supplied **baseline** AST (the AST whose
 * source spans line up byte-for-byte with `original_qmd`) and computes
 * a reconciliation plan against the new AST. Plan 7 removed the
 * internal re-parse: previously the bridge re-parsed `original_qmd`
 * to recover spans, which lost any provenance the host had already
 * attached to the baseline (e.g. `preimage_in` after a prior
 * incremental edit). Now the caller is responsible for the
 * baseline-tier contract.
 *
 * # Arguments
 * * `original_qmd` - The original QMD source text
 * * `baseline_ast_json` - JSON-serialized Pandoc AST whose source
 *   spans correspond to `original_qmd`. **Must be the same tier as
 *   `new_ast_json`** (e.g. both `parse`-tier or both
 *   `parse+sugar`-tier). Mixing tiers will mis-anchor reconciliation
 *   and corrupt the write.
 * * `new_ast_json` - JSON-serialized Pandoc AST representing the
 *   modified document, in the same tier as `baseline_ast_json`.
 *
 * # Returns
 * JSON: `{ "success": true, "qmd": "<result-qmd-text>" }`
 * or `{ "success": false, "error": "...", "diagnostics": [...] }`
 */
export function incremental_write_qmd(original_qmd: string, new_ast_json: string): string;

export function init(): void;

/**
 * Analyze a document in the VFS, returning all intelligence data.
 *
 * This is the primary entry point for hub-client intelligence.
 * Performs a single parse and extracts symbols, folding ranges, and diagnostics.
 *
 * # Arguments
 * * `path` - Path to the file in VFS (e.g., "index.qmd")
 *
 * # Returns
 * JSON: `{ "success": true, "symbols": [...], "foldingRanges": [...], "diagnostics": [...] }`
 * or `{ "success": false, "error": "..." }`
 *
 * # Example
 * ```javascript
 * const result = JSON.parse(lsp_analyze_document("index.qmd"));
 * if (result.success) {
 *     console.log("Symbols:", result.symbols);
 *     console.log("Folding ranges:", result.foldingRanges);
 *     console.log("Diagnostics:", result.diagnostics);
 * }
 * ```
 */
export function lsp_analyze_document(path: string): string;

/**
 * Get diagnostics for a file in the VFS.
 *
 * Returns rich diagnostics matching quarto-error-reporting::DiagnosticMessage
 * structure, including title, problem, hints, and details.
 *
 * # Arguments
 * * `path` - Path to the file in VFS (e.g., "index.qmd")
 *
 * # Returns
 * JSON: `{ "success": true, "diagnostics": [...] }` or `{ "success": false, "error": "..." }`
 *
 * # Example
 * ```javascript
 * const result = JSON.parse(lsp_get_diagnostics("index.qmd"));
 * if (result.success) {
 *     for (const diag of result.diagnostics) {
 *         console.log(`${diag.severity}: ${diag.title}`);
 *         if (diag.problem) console.log(`  Problem: ${diag.problem.content}`);
 *         for (const hint of diag.hints) {
 *             console.log(`  Hint: ${hint.content}`);
 *         }
 *     }
 * }
 * ```
 */
export function lsp_get_diagnostics(path: string): string;

/**
 * Get folding ranges for a file in the VFS.
 *
 * Folding ranges include:
 * - YAML frontmatter (`---` to `---`)
 * - Code cells (` ```{lang}` to ` ``` `)
 * - Sections (header to next same-level-or-higher header)
 *
 * # Arguments
 * * `path` - Path to the file in VFS (e.g., "index.qmd")
 *
 * # Returns
 * JSON: `{ "success": true, "foldingRanges": [...] }` or `{ "success": false, "error": "..." }`
 *
 * # Example
 * ```javascript
 * const result = JSON.parse(lsp_get_folding_ranges("index.qmd"));
 * if (result.success) {
 *     for (const range of result.foldingRanges) {
 *         console.log(`Fold: line ${range.startLine} to ${range.endLine}`);
 *     }
 * }
 * ```
 */
export function lsp_get_folding_ranges(path: string): string;

/**
 * Get semantic tokens for a file in the VFS — drives Monaco's
 * `DocumentSemanticTokensProvider` for `.qmd` syntax highlighting (qmd
 * structure + frontmatter YAML + code-cell interiors).
 *
 * Tokens are absolute `{ line, character, length, tokenType, modifiers }`
 * (UTF-16 code units); the client delta-encodes them into Monaco's 5-tuple
 * form. `tokenType` indexes [`lsp_get_token_legend`].
 *
 * # Arguments
 * * `path` - Path to the file in VFS (e.g., "index.qmd")
 *
 * # Returns
 * JSON: `{ "success": true, "tokens": [...] }` or `{ "success": false, "error": "..." }`.
 * An empty document yields `{ "success": true, "tokens": [] }`. Never panics
 * across the boundary and never returns a partial/garbage list.
 */
export function lsp_get_semantic_tokens(path: string): string;

/**
 * Get document symbols for a file in the VFS.
 *
 * Convenience wrapper around lsp_analyze_document() for callers
 * who only need symbols.
 *
 * # Arguments
 * * `path` - Path to the file in VFS (e.g., "index.qmd")
 *
 * # Returns
 * JSON: `{ "success": true, "symbols": [...] }` or `{ "success": false, "error": "..." }`
 *
 * # Example
 * ```javascript
 * const result = JSON.parse(lsp_get_symbols("index.qmd"));
 * if (result.success) {
 *     for (const symbol of result.symbols) {
 *         console.log(symbol.name, symbol.kind);
 *     }
 * }
 * ```
 */
export function lsp_get_symbols(path: string): string;

/**
 * Return the Monaco token-type legend (`QMD_TOKEN_LEGEND`) as a JSON array.
 *
 * Rust is the source of truth. This export is the **drift-guard test oracle**,
 * not what the provider's `getLegend()` calls — that reads a checked-in TS
 * constant synchronously (the WASM module is initialised lazily, after the
 * provider is registered). A hub-client test asserts the TS constant
 * deep-equals this.
 */
export function lsp_get_token_legend(): string;

/**
 * Parse QMD content and return the Pandoc JSON AST.
 *
 * This is the WASM equivalent of `pampa -f qmd -t json`.
 *
 * # Arguments
 * * `content` - QMD source text
 *
 * # Returns
 * A JS object (not a JSON string; see [`ast_response_to_js`]):
 * `{ success: true, ast: "<json-ast-string>" }`
 * or `{ success: false, error: "...", diagnostics: [...] }`
 *
 * The `ast` field contains the JSON-serialized Pandoc AST with source info,
 * matching the `RustQmdJson` TypeScript type from `@quarto/annotated-qmd`.
 */
export function parse_qmd_content(content: string): any;

/**
 * Parse QMD content to Pandoc AST JSON using the unified pipeline.
 *
 * This function uses the same pipeline infrastructure as `render_qmd_to_html`,
 * ensuring feature parity. It runs through:
 * 1. ParseDocumentStage - Parse QMD to Pandoc AST
 * 2. EngineExecutionStage - Execute code cells (passes through in WASM)
 * 3. AstTransformsStage - Apply Quarto transforms (callouts, metadata, etc.)
 *
 * # Arguments
 * * `content` - QMD source text
 *
 * # Returns
 * A JS object (not a JSON string; see [`ast_response_to_js`]) with:
 * - `success`: true/false
 * - `ast`: the Pandoc AST as a JSON string (on success)
 * - `error`: Error message (on failure)
 * - `diagnostics`: Structured error diagnostics with line/column info
 * - `warnings`: Structured warning diagnostics with line/column info
 *
 * Equivalent to
 * [`parse_qmd_to_ast_with_attribution(content, None)`](parse_qmd_to_ast_with_attribution).
 * Kept as a separate entry point for callers that have no attribution
 * to ship and want the simpler signature.
 */
export function parse_qmd_to_ast(content: string): Promise<any>;

/**
 * Parse QMD content to Pandoc AST JSON, optionally with attribution.
 *
 * When `attribution_json` is `Some(s)`, the JSON string is wrapped in
 * a [`PreBuiltAttributionProvider`] and installed on the
 * `RenderContext`; `AttributionGenerateTransform` and
 * `AttributionRenderTransform` are then invoked **directly** on the
 * AST after the existing 3-stage parse (NOT via the full
 * `AstTransformsStage`, which would also fire every other transform
 * on the q2-debug surface). When `None`, the result is byte-identical
 * to [`parse_qmd_to_ast`] for every fixture — same code path, no
 * provider installed, no transforms fire.
 *
 * # Byte-identicality invariant
 *
 * `parse_qmd_to_ast(content)` is byte-identical to
 * `parse_qmd_to_ast_with_attribution(content, None)` for every
 * fixture. A regression on the `None` branch would break *all*
 * renders, not just attribution ones.
 *
 * [`PreBuiltAttributionProvider`]:
 *     quarto_core::attribution::PreBuiltAttributionProvider
 */
export function parse_qmd_to_ast_with_attribution(content: string, attribution_json?: string | null): Promise<any>;

/**
 * Validate a source file and build its pandoc request. JSON
 * `{ success, diagnostics, format?, request?, share_tree?, source_path? }`. The extension is
 * checked first (Q-24-1, case-insensitive), then `size` (Q-24-2); with an empty `sha256_hex`
 * that is all (validation only: no `request`). Otherwise `size` must be the length of the
 * bytes actually read, and the response carries the request, the empty share tree it uses
 * and the source's virtual path. `size` is an `f64` because a `u64` would cross as a BigInt.
 */
export function prepare_import(file_name: string, size: number, sha256_hex: string): string;

/**
 * Process a template file: extract template-name and produce stripped content.
 *
 * This function parses a QMD template file, extracts the `template-name` metadata
 * field (if present), removes it from the document metadata, and re-serializes
 * the document to QMD format.
 *
 * # Arguments
 * * `content` - The QMD source text of the template
 *
 * # Returns
 * JSON response:
 * - Success: `{ "success": true, "template_name": "..." | null, "stripped_content": "..." }`
 * - Error: `{ "success": false, "error": "..." }`
 *
 * The `template_name` field is `null` if no `template-name` metadata was found.
 * The `stripped_content` contains the template with `template-name` removed from
 * the YAML frontmatter.
 */
export function prepare_template(content: string): string;

/**
 * `{ hits, misses }` of the resolver's project cache. Test support.
 */
export function project_cache_stats(): string;

/**
 * Test entry point for Phase 3 of syntax highlighting — consumed by
 * `hub-client/tests/wasm-highlight.vitest.ts`. Not used in production.
 *
 * Calls through to `quarto_highlight::highlight()`, which is the same
 * `Registry::global().highlight()` → `tree_sitter_highlight::Highlighter`
 * path the native CLI uses. The return value is the JSON triple-array
 * encoding that ends up in the `data-hl-spans` attribute, so if this
 * matches the native golden output for the same `(class, source)`
 * input, the native and WASM highlight paths are equivalent.
 *
 * Returns:
 *   - `Ok(Some(json))` when the class resolves to a built-in grammar
 *     and highlighting succeeds;
 *   - `Ok(None)` when the class is not registered (matches native
 *     fall-through behavior);
 *   - `Err(msg)` if the underlying Highlighter errored — propagated
 *     back to JS as a thrown exception via wasm-bindgen.
 */
export function quarto_highlight_for_test(language_class: string, source: string): string | undefined;

/**
 * Test entry point for Phase 4.3 — consumed by
 * `hub-client/src/services/userGrammarBridge.wasm.test.ts`.
 *
 * Calls the bridge's `UserGrammarProvider::highlight` directly. Unlike
 * the full `render_qmd` path, this does no AST walking — it's the
 * narrowest verification that the JS callback is invoked correctly
 * and its return value flows back through wasm-bindgen as expected.
 */
export function quarto_highlight_with_user_for_test(language_class: string, source: string, user: JsUserGrammars): string | undefined;

/**
 * Regenerate clean QMD buffers for every block that:
 *   (1) has a prefixing ancestor (BlockQuote / BulletList / OrderedList /
 *       DefinitionList), AND
 *   (2) is multi-line in source.
 *
 * Used by the nesting-cursor mode of the block editor so the frontend can
 * edit a nested block without the container's `> ` or list-indent prefix.
 *
 * # Arguments
 * * `content`               — raw QMD source text
 * * `untransformed_ast_json` — pre-pipeline Pandoc JSON for `content`
 *
 * # Returns
 * A JSON object `{ "<siKey>": "<cleanQmd>", ... }`.
 * Returns `"{}"` on any error so the caller always receives a parseable object.
 */
export function regenerate_nested_buffers(content: string, untransformed_ast_json: string): string;

/**
 * Like [`render_page_in_project`], but applies the `q2 preview`
 * format-default substitution: a document with no explicit
 * `format:` key (which the format resolver reports as
 * `html`) renders through the q2-preview pipeline and returns
 * `ast_json`. Explicit non-html formats are honoured as-is.
 *
 * The `q2 preview` SPA calls this entry point. hub-client gets the
 * same substitution through the `prefer_preview_format` argument of
 * [`render_page_in_project_with_attribution`] instead (bd-kltzdhle):
 * this entry point hard-codes [`RenderHost::NativePreview`], which is
 * only right for the SPA.
 *
 * Phase C.4 (bd-kw93.3): if `capture_gz_json` is provided — gzipped
 * JSON bytes of a [`EngineCapture`], the same wire format Phase C.1
 * writes to the capture binary doc — the WASM constructs an
 * [`EngineRegistry::with_replay`] from it. `EngineExecutionStage` then
 * routes calls to [`quarto_core::engine::ReplayEngine`] for the
 * captured engine name; everything else (markdown, future engines)
 * stays on the default registry. The SPA reads the capture binary
 * doc out of the IndexDocument's capture sidecar (V2 schema, C.3)
 * and threads it through this argument.
 *
 * `options` (optional, trailing) is `{ to?: string, metadata?: Record<string,
 * unknown>, captureUntransformedAst?: boolean }`: the live viewer's `--to`
 * (the requested format, which wins over the document's and the project's),
 * `-M` (the render's runtime metadata layer), and the per-render baseline
 * capture gate. Absent options or capture flag preserve capture-on behavior.
 */
export function render_page_for_preview(path: string, user_grammars?: JsUserGrammars | null, capture_gz_json?: Uint8Array | null, options?: any | null): Promise<string>;

/**
 * Render a single page **in the context of its surrounding project**.
 *
 * Phase 9 entry point used by the hub-client live preview.
 * Equivalent to
 * [`render_page_in_project_with_attribution(path, user_grammars, None, None, None, None)`](render_page_in_project_with_attribution).
 * Kept as a separate entry point for callers that have no
 * attribution payload or capture to ship and want the simpler signature.
 */
export function render_page_in_project(path: string, user_grammars?: JsUserGrammars | null): Promise<string>;

/**
 * Render a single page **in the context of its surrounding project**,
 * optionally with attribution data.
 *
 * Phase 9 entry point used by the hub-client live preview. The
 * flow:
 *
 * 1. Read the source from VFS.
 * 2. Discover the project context (walks parent dirs for
 *    `_quarto.yml`).
 * 3. **Single-file** (no `_quarto.yml` ancestor) → fall through
 *    to the existing single-doc render path. Output is byte-
 *    identical to `render_qmd` when `attribution_json` is `None`.
 * 4. **Multi-file project** → drive `ProjectPipeline` with the
 *    WASM `RenderToHtmlRenderer` (HTML) or
 *    `RenderToPreviewAstRenderer` (q2-preview) and
 *    `RenderMode::ActivePage(…)`. Pass-1 runs over every project
 *    file (cache-backed via the Phase-8 `cache_get`/`cache_set`
 *    infra), `pre_render` runs, Pass-2 renders just the active
 *    page, and `post_render` flushes Project-scoped artifacts to
 *    VFS via the same resolver Pass-2 used.
 *
 * When `attribution_json` is `Some(s)`, the JSON string is wrapped
 * in a [`PreBuiltAttributionProvider`] and installed on the active
 * page's `RenderContext`; the attribution-generate and
 * attribution-render transforms (registered in the q2-preview
 * transform pipeline) fire from inside the pipeline, populating
 * `astContext.attribution` and `astContext.attributionActors` on
 * the resulting AST JSON. When `None`, the result is byte-identical
 * to [`render_page_in_project`] for every fixture — same code path,
 * no provider installed, no transforms surface attribution data.
 *
 * # Byte-identicality invariant
 *
 * `render_page_in_project(path, user_grammars)` is byte-identical
 * to `render_page_in_project_with_attribution(path, user_grammars,
 * None, None, None)` for every fixture. A regression on the all-`None`
 * branch would break *all* q2-preview renders, not just attributed
 * or capture-spliced ones.
 *
 * In both branches the response shape is the same `RenderResponse`
 * JSON `render_qmd` returns today — the JS layer doesn't need a
 * new type.
 *
 * # Arguments
 * * `path` - Path to the active QMD file in VFS.
 * * `user_grammars` - Optional user-grammar provider; same
 *   semantics as for [`render_qmd`].
 * * `attribution_json` - Optional serialized transport JSON. Same
 *   shape as the payload accepted by
 *   [`parse_qmd_to_ast_with_attribution`].
 * * `capture_gz_json` - Optional gzipped-JSON `EngineCapture[]`
 *   (bd-sfet3264), same wire format as [`render_page_for_preview`].
 *   When present, the q2-preview pipeline's `CaptureSpliceStage`
 *   folds the recorded engine output into the AST. `None` renders
 *   code cells as source.
 * * `prefer_preview_format` - When `Some(true)`, apply the `q2 preview`
 *   default-format substitution ([`map_format_for_preview`]:
 *   `html → q2-preview`, `revealjs → q2-slides`) before dispatch, so a
 *   document with no `format:` key renders through the q2-preview
 *   pipeline and returns `ast_json`. This is how hub-client makes
 *   q2-preview its default renderer (bd-kltzdhle) while keeping
 *   [`RenderHost::HubClient`] — [`render_page_for_preview`] hard-codes
 *   the native-preview host, which would wrongly suppress the Q-5-12
 *   render-scripts warning in the browser. `None` / `Some(false)` keep
 *   the detected format: byte-identical to the pre-knob behaviour.
 *
 * [`PreBuiltAttributionProvider`]:
 *     quarto_core::attribution::PreBuiltAttributionProvider
 */
export function render_page_in_project_with_attribution(path: string, user_grammars?: JsUserGrammars | null, attribution_json?: string | null, capture_gz_json?: Uint8Array | null, prefer_preview_format?: boolean | null, options?: any | null): Promise<string>;

/**
 * Build the pandoc request for the document at `path`, rendered to `format`
 * (a key of [`get_pandoc_formats`]). Async because the pipeline is; once
 * remote images land (R6) it also fetches. Returns the envelope
 * `{ success, error?, diagnostics, stats: { unexecuted_cells, book }, request? }`;
 * a document with errors and an active path absent from the VFS return no
 * `request`. A document inside a `_quarto.yml` project renders as the
 * project's active page (R7): the request carries that page alone, with the
 * project's metadata and `format:` layers applied. For a book chapter
 * requested as typst, pdf, epub or docx with `options.metadata` `{ 'book-scope': 'book' }` the request
 * is the whole book (R9); with `'chapter'` or no `book-scope` (the active page
 * is the target, so it defaults to the chapter) it is the chapter alone, as
 * pptx always is. A page that is not a chapter is delivered alone
 * with the `Q-5-41` notice (`stats.book.scope` `'none'`), or, for `'book'`,
 * the `Q-5-48` warning. `stats.book` is `{ scope: 'book' | 'chapter' | 'none', chapters }`
 * in a book project, else `null`.
 *
 * `options` (optional, trailing) is `{ metadata?: Record<string, unknown>,
 * attributionJson?: string (the active file's authorship, stamped onto docx
 * comments and tracked changes; ignored by a whole-book request),
 * capturesByPath?: Record<string, Uint8Array>, onProgress?: (index, total,
 * file) => void | Promise<void> }`. `capturesByPath` maps a chapter's
 * `/`-normalized path relative to the VFS project root to its capture blob
 * (`capture_gz_json` serves the active page when the request is
 * chapter-alone). `onProgress` is awaited before each chapter of a book
 * render; the loop also yields to the event loop there, so an
 * `abort_signal` abort lands between chapters. If `onProgress` rejects the
 * call fails with that error.
 *
 * `source_date_epoch` is seconds, as an `f64` because an `i64` would cross
 * as a BigInt and a JS number would throw. `capture_gz_json` is read the way
 * `render_page_for_preview` reads it and spliced in before engine execution;
 * `stats.unexecuted_cells` counts the code cells it left without results.
 * `abort_signal` ties the downloads of remote images to the click (D8.5).
 */
export function render_pandoc_request(path: string, format: string, source_date_epoch?: number | null, capture_gz_json?: Uint8Array | null, typst_available_fonts?: string[] | null, abort_signal?: any | null, options?: any | null): Promise<any>;

/**
 * Render the **printable** form of a document: a standalone HTML page
 * (or reveal deck) suitable for opening as a bare top-level browser tab
 * and printing (issue #315, bd-vhdknrvl).
 *
 * The live preview renders `format: q2-preview` / `format: q2-slides`
 * through the React/AST pipeline (no standalone document to print).
 * This export instead **coerces the preview format to its HTML-output
 * equivalent** (`q2-preview → html`, `q2-slides → revealjs`; see
 * [`coerce_format_for_print`]) and renders through the HTML pipeline
 * **with the document's real path**, so relative image `src`s resolve
 * against the document directory (they are preserved verbatim in the
 * output for the JS-side `makeSelfContainedHtml` inliner to embed).
 *
 * The returned document still references its generated artifacts
 * (theme CSS, reveal.js, fonts) as `/.quarto/project-artifacts/…` VFS
 * URLs; the caller runs `makeSelfContainedHtml` to inline them before
 * opening the tab.
 *
 * # Returns
 * JSON: `{ "success": true, "html": "...", "is_slides": <bool>, ... }`
 * or `{ "success": false, "error": "...", "diagnostics": [...] }`.
 */
export function render_printable(path: string, user_grammars?: JsUserGrammars | null): Promise<string>;

/**
 * Render a QMD file from the virtual filesystem.
 *
 * # Arguments
 * * `path` - Path to the QMD file in VFS (e.g., "index.qmd")
 * * `user_grammars` - Optional user-grammar provider. If present, the
 *   render pipeline consults it for any code block whose language class
 *   the provider recognizes, before falling back to built-in grammars.
 *   The value is consumed by this call; JS callers typically construct
 *   a fresh `JsUserGrammars` per render (re-registering from an in-JS
 *   cache of loaded grammars is cheap).
 *
 * # Returns
 * JSON: `{ "success": true, "html": "..." }` or `{ "success": false, "error": "...", "diagnostics": [...] }`
 */
export function render_qmd(path: string, user_grammars?: JsUserGrammars | null): Promise<string>;

/**
 * Render QMD content directly (without reading from VFS).
 *
 * # Arguments
 * * `content` - QMD source text
 * * `_template_bundle` - Optional template bundle JSON (currently unused, reserved for future use)
 * * `user_grammars` - Optional user-grammar provider; same semantics as
 *   for [`render_qmd`]. Consumed by the call.
 *
 * # Returns
 * JSON: `{ "success": true, "html": "..." }` or `{ "success": false, "error": "...", "diagnostics": [...] }`
 */
export function render_qmd_content(content: string, _template_bundle: string, user_grammars?: JsUserGrammars | null): Promise<string>;

/**
 * The project-aware format resolver (D8.7), the same resolver the render
 * entries use: the document's own `format:` keys (the first is its format),
 * else the `_metadata.yml` chain's, else the surrounding `_quarto.yml`'s, else
 * `html`. The request is for a chapter (the preview's scope).
 *
 * `options.contentOverride` is the editor buffer: when present its front
 * matter is read instead of the VFS copy of `path`. `options.nativeRender`
 * (boolean) says the host has the native render route, so `latex-pdf` resolves
 * as a `download` instead of `neither`.
 *
 * JSON `{ success, error?, source, key, class, pseudoFormat, scope, formats:
 * [{ key, class }], book }` with `source` one of `document | project |
 * default`, `class` one of `preview | download | neither`, and `key`/`class`
 * the document's own resolved format (`formats[0]`; a `typst` document
 * resolves to `typst-pdf`). `pseudoFormat` is the format the live preview
 * renders `key` with, or `null`. `formats` keeps every declared key.
 */
export function resolve_pandoc_formats(path: string, options?: any | null): string;

/**
 * Check if SASS compilation is available.
 *
 * # Returns
 * `true` if SASS compilation is available, `false` otherwise.
 */
export function sass_available(): boolean;

/**
 * Get the name of the SASS compiler being used.
 *
 * # Returns
 * The compiler name (e.g., "dart-sass") or null if not available.
 */
export function sass_compiler_name(): string | undefined;

/**
 * Test function: create a Lua VM and run a simple script.
 * Returns the result string or an error message.
 */
export function test_lua(script: string): string;

/**
 * Test entry point: validates that mlua's `async` feature works on wasm32.
 * Returns "ok:async_result" on success or "error:<msg>" on failure.
 */
export function test_lua_async(): Promise<string>;

/**
 * Basic unwind test — no Lua, just catch_unwind.
 */
export function test_unwind(): string;

/**
 * The first line of the `.typ` a `post: compile_typst` request compiles:
 * pins the document date to `source_date_epoch` (seconds, UTC) so the PDF
 * does not depend on the clock. Empty when the epoch is out of range.
 */
export function typst_date_prelude(source_date_epoch: number): string;

/**
 * Add a binary file to the virtual filesystem.
 *
 * # Arguments
 * * `path` - File path
 * * `content` - File content as bytes (Uint8Array from JS)
 *
 * # Returns
 * JSON: `{ "success": true }` or `{ "success": false, "error": "..." }`
 */
export function vfs_add_binary_file(path: string, content: Uint8Array): string;

/**
 * Add a text file to the virtual filesystem.
 *
 * # Arguments
 * * `path` - File path (e.g., "index.qmd" or "chapters/intro.qmd")
 * * `content` - File content as UTF-8 string
 *
 * # Returns
 * JSON: `{ "success": true }` or `{ "success": false, "error": "..." }`
 */
export function vfs_add_file(path: string, content: string): string;

/**
 * Clear user files from the virtual filesystem.
 *
 * This clears project files while preserving embedded resources
 * (Bootstrap SCSS files under `/__quarto_resources__/`).
 *
 * # ⚠️  Session-teardown only
 *
 * **Do not call between renders.** Phase 9 (hub-client project
 * rendering) makes the VFS load-bearing across renders:
 * `WebsiteProjectType::post_render` flushes Project-scoped
 * artifacts (theme CSS, shared JS) to
 * `/.quarto/project-artifacts/...`, and the iframe post-processor
 * reads those entries back from VFS by absolute path. Clearing
 * mid-session loses these artifacts and breaks the next preview
 * (broken `<link rel="stylesheet">` to theme CSS, missing
 * quarto-nav JS).
 *
 * Safe call sites: session disconnect, project switch, end-to-end
 * test teardown. See
 * `claude-notes/plans/2026-04-27-websites-phase-9.md` §Decision 7.
 *
 * # Returns
 * JSON: `{ "success": true }`
 */
export function vfs_clear(): string;

/**
 * Get the current runtime metadata.
 *
 * # Returns
 * JSON: `{ "success": true, "content": "..." }` with YAML string,
 * or `{ "success": true, "content": null }` if no metadata is set
 */
export function vfs_get_runtime_metadata(): string;

/**
 * List all files in the virtual filesystem.
 *
 * # Returns
 * JSON: `{ "success": true, "files": ["path1", "path2", ...] }`
 */
export function vfs_list_files(): string;

/**
 * Read a binary file from the virtual filesystem.
 *
 * Returns the content as base64-encoded string, suitable for data URLs.
 *
 * # Arguments
 * * `path` - File path to read
 *
 * # Returns
 * JSON: `{ "success": true, "content": "<base64>" }` or `{ "success": false, "error": "..." }`
 */
export function vfs_read_binary_file(path: string): string;

/**
 * Read a text file from the virtual filesystem.
 *
 * # Arguments
 * * `path` - File path to read
 *
 * # Returns
 * JSON: `{ "success": true, "content": "..." }` or `{ "success": false, "error": "..." }`
 */
export function vfs_read_file(path: string): string;

/**
 * Remove a file from the virtual filesystem.
 *
 * # Arguments
 * * `path` - File path to remove
 *
 * # Returns
 * JSON: `{ "success": true }` or `{ "success": false, "error": "File not found" }`
 */
export function vfs_remove_file(path: string): string;

/**
 * Set runtime metadata for the configuration merge pipeline.
 *
 * Runtime metadata is merged as the highest-precedence layer, above project,
 * directory, and document metadata. This allows the host environment to inject
 * settings like `format.html.source-location: full` for scroll sync.
 *
 * # Arguments
 * * `yaml` - YAML string with metadata to inject, or empty string to clear
 *
 * # Returns
 * JSON: `{ "success": true }` or `{ "success": false, "error": "..." }`
 *
 * # Example
 *
 * ```javascript
 * vfs_set_runtime_metadata("format:\n  html:\n    source-location: full\n");
 * ```
 */
export function vfs_set_runtime_metadata(yaml: string): string;

export type InitInput = RequestInfo | URL | Response | BufferSource | WebAssembly.Module;

export interface InitOutput {
    readonly memory: WebAssembly.Memory;
    readonly memcmp: (a: number, b: number, c: number) => number;
    readonly __wbg_jsusergrammars_free: (a: number, b: number) => void;
    readonly apply_node_edit: (a: number, b: number, c: number, d: number, e: number, f: number, g: number, h: number) => [number, number];
    readonly ast_to_qmd: (a: number, b: number) => [number, number];
    readonly classify_import_failure: (a: number, b: number, c: number, d: number, e: number) => [number, number];
    readonly classify_pandoc_completion: (a: number, b: number, c: number, d: number, e: number, f: number, g: number, h: number, i: number) => [number, number];
    readonly compile_default_bootstrap_css: (a: number) => any;
    readonly compile_scss: (a: number, b: number, c: number, d: number, e: number) => any;
    readonly compile_scss_with_bootstrap: (a: number, b: number, c: number) => any;
    readonly compile_theme_css_by_name: (a: number, b: number, c: number) => any;
    readonly create_project: (a: number, b: number, c: number, d: number) => [number, number];
    readonly finish_import: (a: number, b: number, c: number, d: number, e: number, f: number, g: number, h: number, i: number, j: number) => [number, number];
    readonly get_builtin_template: (a: number, b: number) => [number, number];
    readonly get_import_formats: () => [number, number];
    readonly get_pandoc_formats: () => [number, number];
    readonly get_pandoc_share_tree: () => any;
    readonly get_pandoc_share_tree_version: () => [number, number];
    readonly get_project_choices: () => [number, number];
    readonly get_typst_assets: () => any;
    readonly get_typst_assets_version: () => [number, number];
    readonly incremental_write_qmd: (a: number, b: number, c: number, d: number) => [number, number];
    readonly init: () => void;
    readonly jsusergrammars_new: () => number;
    readonly jsusergrammars_register: (a: number, b: number, c: number, d: any) => void;
    readonly lsp_analyze_document: (a: number, b: number) => [number, number];
    readonly lsp_get_diagnostics: (a: number, b: number) => [number, number];
    readonly lsp_get_folding_ranges: (a: number, b: number) => [number, number];
    readonly lsp_get_semantic_tokens: (a: number, b: number) => [number, number];
    readonly lsp_get_symbols: (a: number, b: number) => [number, number];
    readonly lsp_get_token_legend: () => [number, number];
    readonly parse_qmd_content: (a: number, b: number) => any;
    readonly parse_qmd_to_ast: (a: number, b: number) => any;
    readonly parse_qmd_to_ast_with_attribution: (a: number, b: number, c: number, d: number) => any;
    readonly prepare_import: (a: number, b: number, c: number, d: number, e: number) => [number, number];
    readonly prepare_template: (a: number, b: number) => [number, number];
    readonly project_cache_stats: () => [number, number];
    readonly quarto_highlight_for_test: (a: number, b: number, c: number, d: number) => [number, number, number, number];
    readonly quarto_highlight_with_user_for_test: (a: number, b: number, c: number, d: number, e: number) => [number, number, number, number];
    readonly regenerate_nested_buffers: (a: number, b: number, c: number, d: number) => [number, number];
    readonly render_page_for_preview: (a: number, b: number, c: number, d: number, e: number, f: number) => any;
    readonly render_page_in_project: (a: number, b: number, c: number) => any;
    readonly render_page_in_project_with_attribution: (a: number, b: number, c: number, d: number, e: number, f: number, g: number, h: number, i: number) => any;
    readonly render_pandoc_request: (a: number, b: number, c: number, d: number, e: number, f: number, g: number, h: number, i: number, j: number, k: number, l: number) => any;
    readonly render_printable: (a: number, b: number, c: number) => any;
    readonly render_qmd: (a: number, b: number, c: number) => any;
    readonly render_qmd_content: (a: number, b: number, c: number, d: number, e: number) => any;
    readonly resolve_pandoc_formats: (a: number, b: number, c: number) => [number, number];
    readonly sass_available: () => number;
    readonly sass_compiler_name: () => [number, number];
    readonly test_lua: (a: number, b: number) => [number, number];
    readonly test_lua_async: () => any;
    readonly test_unwind: () => [number, number];
    readonly typst_date_prelude: (a: number) => [number, number];
    readonly vfs_add_binary_file: (a: number, b: number, c: number, d: number) => [number, number];
    readonly vfs_clear: () => [number, number];
    readonly vfs_get_runtime_metadata: () => [number, number];
    readonly vfs_list_files: () => [number, number];
    readonly vfs_read_binary_file: (a: number, b: number) => [number, number];
    readonly vfs_read_file: (a: number, b: number) => [number, number];
    readonly vfs_remove_file: (a: number, b: number) => [number, number];
    readonly vfs_set_runtime_metadata: (a: number, b: number) => [number, number];
    readonly luaopen_io: (a: number) => number;
    readonly ts_highlight_buffer_content: (a: number) => number;
    readonly ts_highlight_buffer_delete: (a: number) => void;
    readonly ts_highlight_buffer_len: (a: number) => number;
    readonly ts_highlight_buffer_line_count: (a: number) => number;
    readonly ts_highlight_buffer_line_offsets: (a: number) => number;
    readonly ts_highlight_buffer_new: () => number;
    readonly ts_highlighter_add_language: (a: number, b: number, c: number, d: number, e: number, f: number, g: number, h: number, i: number, j: number, k: number) => number;
    readonly ts_highlighter_delete: (a: number) => void;
    readonly ts_highlighter_highlight: (a: number, b: number, c: number, d: number, e: number, f: number) => number;
    readonly ts_highlighter_new: (a: number, b: number, c: number) => number;
    readonly strlen: (a: number) => number;
    readonly __errno_location: () => number;
    readonly abort: () => void;
    readonly abs: (a: number) => number;
    readonly calloc: (a: number, b: number) => number;
    readonly clock: () => number;
    readonly fclose: (a: number) => number;
    readonly fdopen: (a: number, b: number) => number;
    readonly feof: (a: number) => number;
    readonly fgets: (a: number, b: number, c: number) => number;
    readonly fopen: (a: number, b: number) => number;
    readonly fprintf: (a: number, b: number, c: number) => number;
    readonly fputc: (a: number, b: number) => number;
    readonly fputs: (a: number, b: number) => number;
    readonly fread: (a: number, b: number, c: number, d: number) => number;
    readonly free: (a: number) => void;
    readonly freopen: (a: number, b: number, c: number) => number;
    readonly frexp: (a: number, b: number) => number;
    readonly fwrite: (a: number, b: number, c: number, d: number) => number;
    readonly getc: (a: number) => number;
    readonly isalnum: (a: number) => number;
    readonly isalpha: (a: number) => number;
    readonly iscntrl: (a: number) => number;
    readonly isdigit: (a: number) => number;
    readonly isgraph: (a: number) => number;
    readonly islower: (a: number) => number;
    readonly isprint: (a: number) => number;
    readonly ispunct: (a: number) => number;
    readonly isspace: (a: number) => number;
    readonly isupper: (a: number) => number;
    readonly iswalnum: (a: number) => number;
    readonly iswalpha: (a: number) => number;
    readonly iswdigit: (a: number) => number;
    readonly iswspace: (a: number) => number;
    readonly isxdigit: (a: number) => number;
    readonly localeconv: () => number;
    readonly malloc: (a: number) => number;
    readonly memchr: (a: number, b: number, c: number) => number;
    readonly memcpy: (a: number, b: number, c: number) => number;
    readonly memmove: (a: number, b: number, c: number) => number;
    readonly memset: (a: number, b: number, c: number) => number;
    readonly realloc: (a: number, b: number) => number;
    readonly rust_lua_protected_call: (a: number, b: number, c: number) => number;
    readonly rust_lua_throw: () => void;
    readonly snprintf: (a: number, b: number, c: number, d: number) => number;
    readonly strchr: (a: number, b: number) => number;
    readonly strcmp: (a: number, b: number) => number;
    readonly strcpy: (a: number, b: number) => number;
    readonly strerror: (a: number) => number;
    readonly strncmp: (a: number, b: number, c: number) => number;
    readonly strncpy: (a: number, b: number, c: number) => number;
    readonly strpbrk: (a: number, b: number) => number;
    readonly strspn: (a: number, b: number) => number;
    readonly strtod: (a: number, b: number) => number;
    readonly time: (a: number) => number;
    readonly tolower: (a: number) => number;
    readonly toupper: (a: number) => number;
    readonly towlower: (a: number) => number;
    readonly towupper: (a: number) => number;
    readonly vsnprintf: (a: number, b: number, c: number, d: number) => number;
    readonly strcoll: (a: number, b: number) => number;
    readonly ferror: (a: number) => number;
    readonly fflush: (a: number) => number;
    readonly luaopen_os: (a: number) => number;
    readonly luaopen_package: (a: number) => number;
    readonly vfs_add_file: (a: number, b: number, c: number, d: number) => [number, number];
    readonly wasm_bindgen_e6dd3b72b8528407___closure__destroy___dyn_core_7fba4988cc51665f___ops__function__FnMut_____Output_______: (a: number, b: number) => void;
    readonly wasm_bindgen_e6dd3b72b8528407___closure__destroy___dyn_core_7fba4988cc51665f___ops__function__FnMut__wasm_bindgen_e6dd3b72b8528407___JsValue____Output___core_7fba4988cc51665f___result__Result_____wasm_bindgen_e6dd3b72b8528407___JsError___: (a: number, b: number) => void;
    readonly wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke___wasm_bindgen_e6dd3b72b8528407___JsValue__core_7fba4988cc51665f___result__Result_____wasm_bindgen_e6dd3b72b8528407___JsError___true_: (a: number, b: number, c: any) => [number, number];
    readonly wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke___js_sys_fbda59d598b635af___Function_fn_wasm_bindgen_e6dd3b72b8528407___JsValue_____wasm_bindgen_e6dd3b72b8528407___sys__Undefined___js_sys_fbda59d598b635af___Function_fn_wasm_bindgen_e6dd3b72b8528407___JsValue_____wasm_bindgen_e6dd3b72b8528407___sys__Undefined_______true_: (a: number, b: number, c: any, d: any) => void;
    readonly wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke_______true_: (a: number, b: number) => void;
    readonly __wbindgen_malloc: (a: number, b: number) => number;
    readonly __wbindgen_realloc: (a: number, b: number, c: number, d: number) => number;
    readonly __wbindgen_free: (a: number, b: number, c: number) => void;
    readonly __externref_table_alloc: () => number;
    readonly __wbindgen_externrefs: WebAssembly.Table;
    readonly __externref_table_dealloc: (a: number) => void;
    readonly __wbindgen_start: () => void;
}

export type SyncInitInput = BufferSource | WebAssembly.Module;

/**
 * Instantiates the given `module`, which can either be bytes or
 * a precompiled `WebAssembly.Module`.
 *
 * @param {{ module: SyncInitInput }} module - Passing `SyncInitInput` directly is deprecated.
 *
 * @returns {InitOutput}
 */
export function initSync(module: { module: SyncInitInput } | SyncInitInput): InitOutput;

/**
 * If `module_or_path` is {RequestInfo} or {URL}, makes a request and
 * for everything else, calls `WebAssembly.instantiate` directly.
 *
 * @param {{ module_or_path: InitInput | Promise<InitInput> }} module_or_path - Passing `InitInput` directly is deprecated.
 *
 * @returns {Promise<InitOutput>}
 */
export default function __wbg_init (module_or_path?: { module_or_path: InitInput | Promise<InitInput> } | InitInput | Promise<InitInput>): Promise<InitOutput>;
