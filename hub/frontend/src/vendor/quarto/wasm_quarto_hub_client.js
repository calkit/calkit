/* @ts-self-types="./wasm_quarto_hub_client.d.ts" */
import { jsCacheClearNamespace, jsCacheDelete, jsCacheGet, jsCacheSet } from '/src/wasm-js-bridge/cache.js';
import { jsFetchUrlHardened, jsFetchUrl } from '/src/wasm-js-bridge/fetch.js';
import { jsRasterizeSvg } from '/src/wasm-js-bridge/rasterize.js';
import { jsCompileSass } from '/src/wasm-js-bridge/sass.js';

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
    __destroy_into_raw() {
        const ptr = this.__wbg_ptr;
        this.__wbg_ptr = 0;
        JsUserGrammarsFinalization.unregister(this);
        return ptr;
    }
    free() {
        const ptr = this.__destroy_into_raw();
        __wbg_termination_guard();
        try {
            wasm.__wbg_jsusergrammars_free(ptr, 0);
        } catch(e) {
            __wbg_handle_catch(e);
        }

    }
    constructor() {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.jsusergrammars_new();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        this.__wbg_ptr = ret >>> 0;
        JsUserGrammarsFinalization.register(this, this.__wbg_ptr, this);
        return this;
    }
    /**
     * Register a highlight callback for a given language class. If a
     * callback was already registered for `language_class`, it is
     * replaced — this matches the "user grammar wins on collision"
     * semantics of the native loader.
     * @param {string} language_class
     * @param {Function} highlight_fn
     */
    register(language_class, highlight_fn) {
        const ptr0 = passStringToWasm0(language_class, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        __wbg_termination_guard();
        try {
            wasm.jsusergrammars_register(this.__wbg_ptr, ptr0, len0, highlight_fn);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}
if (Symbol.dispose) JsUserGrammars.prototype[Symbol.dispose] = JsUserGrammars.prototype.free;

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
 * @param {string} content
 * @param {string} untransformed_ast_json
 * @param {string} destination_source_info_json
 * @param {string} modified_subtree_json
 * @returns {string}
 */
export function apply_node_edit(content, untransformed_ast_json, destination_source_info_json, modified_subtree_json) {
    let deferred5_0;
    let deferred5_1;
    try {
        const ptr0 = passStringToWasm0(content, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        const ptr1 = passStringToWasm0(untransformed_ast_json, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len1 = WASM_VECTOR_LEN;
        const ptr2 = passStringToWasm0(destination_source_info_json, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len2 = WASM_VECTOR_LEN;
        const ptr3 = passStringToWasm0(modified_subtree_json, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len3 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.apply_node_edit(ptr0, len0, ptr1, len1, ptr2, len2, ptr3, len3);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred5_0 = ret[0];
        deferred5_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred5_0, deferred5_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} ast_json
 * @returns {string}
 */
export function ast_to_qmd(ast_json) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(ast_json, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.ast_to_qmd(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Turn a failed import run into Q-24 diagnostics. JSON `{ diagnostics }`. `kind` is the
 * host's `RunFailureKind`; `status` is `null` when pandoc didn't exit (crash, timeout).
 * @param {string} kind
 * @param {number | null | undefined} status
 * @param {string} stderr
 * @returns {string}
 */
export function classify_import_failure(kind, status, stderr) {
    let deferred3_0;
    let deferred3_1;
    try {
        const ptr0 = passStringToWasm0(kind, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        const ptr1 = passStringToWasm0(stderr, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len1 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.classify_import_failure(ptr0, len0, isLikeNone(status) ? 0x100000001 : (status) >> 0, ptr1, len1);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred3_0 = ret[0];
        deferred3_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred3_0, deferred3_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Classify a finished pandoc run. Returns JSON
 * `{ success, diagnostics }`: on a zero exit the `Q-11-1` warnings found on
 * stderr; otherwise the `Q-20-3` error carrying `json_path` (the request's
 * virtual input path, not claimed to be retained) and the stderr verbatim.
 * `status` is a description such as `"exit status: 64"`.
 * @param {string} stage_name
 * @param {boolean} success
 * @param {string} status
 * @param {string} stderr
 * @param {string} json_path
 * @returns {string}
 */
export function classify_pandoc_completion(stage_name, success, status, stderr, json_path) {
    let deferred5_0;
    let deferred5_1;
    try {
        const ptr0 = passStringToWasm0(stage_name, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        const ptr1 = passStringToWasm0(status, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len1 = WASM_VECTOR_LEN;
        const ptr2 = passStringToWasm0(stderr, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len2 = WASM_VECTOR_LEN;
        const ptr3 = passStringToWasm0(json_path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len3 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.classify_pandoc_completion(ptr0, len0, success, ptr1, len1, ptr2, len2, ptr3, len3);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred5_0 = ret[0];
        deferred5_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred5_0, deferred5_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {boolean} minified
 * @returns {Promise<string>}
 */
export function compile_default_bootstrap_css(minified) {
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.compile_default_bootstrap_css(minified);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} scss
 * @param {boolean} minified
 * @param {string} load_paths_json
 * @returns {Promise<string>}
 */
export function compile_scss(scss, minified, load_paths_json) {
    const ptr0 = passStringToWasm0(scss, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    const ptr1 = passStringToWasm0(load_paths_json, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len1 = WASM_VECTOR_LEN;
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.compile_scss(ptr0, len0, minified, ptr1, len1);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} scss
 * @param {boolean} minified
 * @returns {Promise<string>}
 */
export function compile_scss_with_bootstrap(scss, minified) {
    const ptr0 = passStringToWasm0(scss, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.compile_scss_with_bootstrap(ptr0, len0, minified);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} theme_name
 * @param {boolean} minified
 * @returns {Promise<string>}
 */
export function compile_theme_css_by_name(theme_name, minified) {
    const ptr0 = passStringToWasm0(theme_name, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.compile_theme_css_by_name(ptr0, len0, minified);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} choice_id
 * @param {string} title
 * @returns {string}
 */
export function create_project(choice_id, title) {
    let deferred3_0;
    let deferred3_1;
    try {
        const ptr0 = passStringToWasm0(choice_id, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        const ptr1 = passStringToWasm0(title, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len1 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.create_project(ptr0, len0, ptr1, len1);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred3_0 = ret[0];
        deferred3_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred3_0, deferred3_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Turn pandoc's JSON into qmd. JSON `{ success, diagnostics, qmd?, media_plan? }` with
 * `media_plan: [{ pandoc_path, project_path }]`. `target_qmd_path` and every
 * `project_path` are project-relative, `/`-separated, with no leading slash.
 * `media_manifest_json` is the interface-2 manifest. `format` is the pandoc reader name
 * `prepare_import` returned; it is optional and only `pptx` changes the output (I6).
 * A fatal error (Q-24-12) is `success: false` with no `qmd`.
 * @param {string} json_text
 * @param {string} stderr
 * @param {string} target_qmd_path
 * @param {string} media_manifest_json
 * @param {string | null} [format]
 * @returns {string}
 */
export function finish_import(json_text, stderr, target_qmd_path, media_manifest_json, format) {
    let deferred6_0;
    let deferred6_1;
    try {
        const ptr0 = passStringToWasm0(json_text, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        const ptr1 = passStringToWasm0(stderr, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len1 = WASM_VECTOR_LEN;
        const ptr2 = passStringToWasm0(target_qmd_path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len2 = WASM_VECTOR_LEN;
        const ptr3 = passStringToWasm0(media_manifest_json, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len3 = WASM_VECTOR_LEN;
        var ptr4 = isLikeNone(format) ? 0 : passStringToWasm0(format, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        var len4 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.finish_import(ptr0, len0, ptr1, len1, ptr2, len2, ptr3, len3, ptr4, len4);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred6_0 = ret[0];
        deferred6_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred6_0, deferred6_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Get a built-in template as a JSON bundle.
 *
 * # Arguments
 * * `name` - Template name ("html5" or "plain")
 *
 * # Returns
 * Template bundle JSON or `{ "error": "..." }`
 * @param {string} name
 * @returns {string}
 */
export function get_builtin_template(name) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(name, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.get_builtin_template(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * JSON `{ formats: [{ id, label, extensions, mime_types }], max_source_bytes }`: the formats
 * the importer reads and the source size cap. The single source for the picker's `accept`
 * filter, drop interception and the size check (I19); TS keeps no copy.
 * @returns {string}
 */
export function get_import_formats() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.get_import_formats();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * JSON `{ formats: [{ key, label, extension, mime, available, hidden }] }`:
 * the formats pandoc.wasm can produce, in menu order (D8). `hidden` rows are
 * accepted by `render_pandoc_request` but not offered (none today; `pdf` was, until H8).
 * @returns {string}
 */
export function get_pandoc_formats() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.get_pandoc_formats();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * `{ share_tree_version, files: [{ path, bytes: Uint8Array }] }`, paths
 * relative to `request.share_tree_path`.
 * @returns {any}
 */
export function get_pandoc_share_tree() {
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.get_pandoc_share_tree();;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

/**
 * SHA-256 identifying the share tree (`request.share_tree_version`). The
 * host re-reads [`get_pandoc_share_tree`] only when this changes.
 * @returns {string}
 */
export function get_pandoc_share_tree_version() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.get_pandoc_share_tree_version();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @returns {string}
 */
export function get_project_choices() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.get_project_choices();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * `{ typst_assets_version, files: [{ path, bytes: Uint8Array }] }`: the
 * vendored typst packages and Font Awesome fonts, paths relative to a
 * package-cache root (`packages/preview/<name>/<version>/...`) and a font
 * directory (`fonts/...`).
 * @returns {any}
 */
export function get_typst_assets() {
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.get_typst_assets();;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

/**
 * SHA-256 identifying the typst assets (`get_typst_assets`). Separate from
 * the pandoc share tree: only a PDF compile reads them.
 * @returns {string}
 */
export function get_typst_assets_version() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.get_typst_assets_version();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} original_qmd
 * @param {string} new_ast_json
 * @returns {string}
 */
export function incremental_write_qmd(original_qmd, new_ast_json) {
    let deferred3_0;
    let deferred3_1;
    try {
        const ptr0 = passStringToWasm0(original_qmd, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        const ptr1 = passStringToWasm0(new_ast_json, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len1 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.incremental_write_qmd(ptr0, len0, ptr1, len1);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred3_0 = ret[0];
        deferred3_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred3_0, deferred3_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

export function init() {
    __wbg_termination_guard();
    try {
        wasm.init();
    } catch(e) {
        __wbg_handle_catch(e);
    }
}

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
 * @param {string} path
 * @returns {string}
 */
export function lsp_analyze_document(path) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.lsp_analyze_document(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} path
 * @returns {string}
 */
export function lsp_get_diagnostics(path) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.lsp_get_diagnostics(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} path
 * @returns {string}
 */
export function lsp_get_folding_ranges(path) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.lsp_get_folding_ranges(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} path
 * @returns {string}
 */
export function lsp_get_semantic_tokens(path) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.lsp_get_semantic_tokens(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} path
 * @returns {string}
 */
export function lsp_get_symbols(path) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.lsp_get_symbols(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Return the Monaco token-type legend (`QMD_TOKEN_LEGEND`) as a JSON array.
 *
 * Rust is the source of truth. This export is the **drift-guard test oracle**,
 * not what the provider's `getLegend()` calls — that reads a checked-in TS
 * constant synchronously (the WASM module is initialised lazily, after the
 * provider is registered). A hub-client test asserts the TS constant
 * deep-equals this.
 * @returns {string}
 */
export function lsp_get_token_legend() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.lsp_get_token_legend();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} content
 * @returns {any}
 */
export function parse_qmd_content(content) {
    const ptr0 = passStringToWasm0(content, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.parse_qmd_content(ptr0, len0);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} content
 * @returns {Promise<any>}
 */
export function parse_qmd_to_ast(content) {
    const ptr0 = passStringToWasm0(content, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.parse_qmd_to_ast(ptr0, len0);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} content
 * @param {string | null} [attribution_json]
 * @returns {Promise<any>}
 */
export function parse_qmd_to_ast_with_attribution(content, attribution_json) {
    const ptr0 = passStringToWasm0(content, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    var ptr1 = isLikeNone(attribution_json) ? 0 : passStringToWasm0(attribution_json, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    var len1 = WASM_VECTOR_LEN;
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.parse_qmd_to_ast_with_attribution(ptr0, len0, ptr1, len1);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

/**
 * Validate a source file and build its pandoc request. JSON
 * `{ success, diagnostics, format?, request?, share_tree?, source_path? }`. The extension is
 * checked first (Q-24-1, case-insensitive), then `size` (Q-24-2); with an empty `sha256_hex`
 * that is all (validation only: no `request`). Otherwise `size` must be the length of the
 * bytes actually read, and the response carries the request, the empty share tree it uses
 * and the source's virtual path. `size` is an `f64` because a `u64` would cross as a BigInt.
 * @param {string} file_name
 * @param {number} size
 * @param {string} sha256_hex
 * @returns {string}
 */
export function prepare_import(file_name, size, sha256_hex) {
    let deferred3_0;
    let deferred3_1;
    try {
        const ptr0 = passStringToWasm0(file_name, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        const ptr1 = passStringToWasm0(sha256_hex, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len1 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.prepare_import(ptr0, len0, size, ptr1, len1);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred3_0 = ret[0];
        deferred3_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred3_0, deferred3_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} content
 * @returns {string}
 */
export function prepare_template(content) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(content, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.prepare_template(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * `{ hits, misses }` of the resolver's project cache. Test support.
 * @returns {string}
 */
export function project_cache_stats() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.project_cache_stats();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} language_class
 * @param {string} source
 * @returns {string | undefined}
 */
export function quarto_highlight_for_test(language_class, source) {
    const ptr0 = passStringToWasm0(language_class, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    const ptr1 = passStringToWasm0(source, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len1 = WASM_VECTOR_LEN;
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.quarto_highlight_for_test(ptr0, len0, ptr1, len1);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    if (ret[3]) {
        throw takeFromExternrefTable0(ret[2]);
    }
    let v3;
    if (ret[0] !== 0) {
        v3 = getStringFromWasm0(ret[0], ret[1]).slice();
        wasm.__wbindgen_free(ret[0], ret[1] * 1, 1);
    }
    return v3;
}

/**
 * Test entry point for Phase 4.3 — consumed by
 * `hub-client/src/services/userGrammarBridge.wasm.test.ts`.
 *
 * Calls the bridge's `UserGrammarProvider::highlight` directly. Unlike
 * the full `render_qmd` path, this does no AST walking — it's the
 * narrowest verification that the JS callback is invoked correctly
 * and its return value flows back through wasm-bindgen as expected.
 * @param {string} language_class
 * @param {string} source
 * @param {JsUserGrammars} user
 * @returns {string | undefined}
 */
export function quarto_highlight_with_user_for_test(language_class, source, user) {
    const ptr0 = passStringToWasm0(language_class, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    const ptr1 = passStringToWasm0(source, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len1 = WASM_VECTOR_LEN;
    _assertClass(user, JsUserGrammars);
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.quarto_highlight_with_user_for_test(ptr0, len0, ptr1, len1, user.__wbg_ptr);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    if (ret[3]) {
        throw takeFromExternrefTable0(ret[2]);
    }
    let v3;
    if (ret[0] !== 0) {
        v3 = getStringFromWasm0(ret[0], ret[1]).slice();
        wasm.__wbindgen_free(ret[0], ret[1] * 1, 1);
    }
    return v3;
}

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
 * @param {string} content
 * @param {string} untransformed_ast_json
 * @returns {string}
 */
export function regenerate_nested_buffers(content, untransformed_ast_json) {
    let deferred3_0;
    let deferred3_1;
    try {
        const ptr0 = passStringToWasm0(content, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        const ptr1 = passStringToWasm0(untransformed_ast_json, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len1 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.regenerate_nested_buffers(ptr0, len0, ptr1, len1);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred3_0 = ret[0];
        deferred3_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred3_0, deferred3_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} path
 * @param {JsUserGrammars | null} [user_grammars]
 * @param {Uint8Array | null} [capture_gz_json]
 * @param {any | null} [options]
 * @returns {Promise<string>}
 */
export function render_page_for_preview(path, user_grammars, capture_gz_json, options) {
    const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    let ptr1 = 0;
    if (!isLikeNone(user_grammars)) {
        _assertClass(user_grammars, JsUserGrammars);
        ptr1 = user_grammars.__destroy_into_raw();
    }
    var ptr2 = isLikeNone(capture_gz_json) ? 0 : passArray8ToWasm0(capture_gz_json, wasm.__wbindgen_malloc);
    var len2 = WASM_VECTOR_LEN;
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.render_page_for_preview(ptr0, len0, ptr1, ptr2, len2, isLikeNone(options) ? 0 : addToExternrefTable0(options));;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

/**
 * Render a single page **in the context of its surrounding project**.
 *
 * Phase 9 entry point used by the hub-client live preview.
 * Equivalent to
 * [`render_page_in_project_with_attribution(path, user_grammars, None, None, None, None)`](render_page_in_project_with_attribution).
 * Kept as a separate entry point for callers that have no
 * attribution payload or capture to ship and want the simpler signature.
 * @param {string} path
 * @param {JsUserGrammars | null} [user_grammars]
 * @returns {Promise<string>}
 */
export function render_page_in_project(path, user_grammars) {
    const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    let ptr1 = 0;
    if (!isLikeNone(user_grammars)) {
        _assertClass(user_grammars, JsUserGrammars);
        ptr1 = user_grammars.__destroy_into_raw();
    }
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.render_page_in_project(ptr0, len0, ptr1);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} path
 * @param {JsUserGrammars | null} [user_grammars]
 * @param {string | null} [attribution_json]
 * @param {Uint8Array | null} [capture_gz_json]
 * @param {boolean | null} [prefer_preview_format]
 * @param {any | null} [options]
 * @returns {Promise<string>}
 */
export function render_page_in_project_with_attribution(path, user_grammars, attribution_json, capture_gz_json, prefer_preview_format, options) {
    const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    let ptr1 = 0;
    if (!isLikeNone(user_grammars)) {
        _assertClass(user_grammars, JsUserGrammars);
        ptr1 = user_grammars.__destroy_into_raw();
    }
    var ptr2 = isLikeNone(attribution_json) ? 0 : passStringToWasm0(attribution_json, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    var len2 = WASM_VECTOR_LEN;
    var ptr3 = isLikeNone(capture_gz_json) ? 0 : passArray8ToWasm0(capture_gz_json, wasm.__wbindgen_malloc);
    var len3 = WASM_VECTOR_LEN;
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.render_page_in_project_with_attribution(ptr0, len0, ptr1, ptr2, len2, ptr3, len3, isLikeNone(prefer_preview_format) ? 0xFFFFFF : prefer_preview_format ? 1 : 0, isLikeNone(options) ? 0 : addToExternrefTable0(options));;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} path
 * @param {string} format
 * @param {number | null} [source_date_epoch]
 * @param {Uint8Array | null} [capture_gz_json]
 * @param {string[] | null} [typst_available_fonts]
 * @param {any | null} [abort_signal]
 * @param {any | null} [options]
 * @returns {Promise<any>}
 */
export function render_pandoc_request(path, format, source_date_epoch, capture_gz_json, typst_available_fonts, abort_signal, options) {
    const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    const ptr1 = passStringToWasm0(format, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len1 = WASM_VECTOR_LEN;
    var ptr2 = isLikeNone(capture_gz_json) ? 0 : passArray8ToWasm0(capture_gz_json, wasm.__wbindgen_malloc);
    var len2 = WASM_VECTOR_LEN;
    var ptr3 = isLikeNone(typst_available_fonts) ? 0 : passArrayJsValueToWasm0(typst_available_fonts, wasm.__wbindgen_malloc);
    var len3 = WASM_VECTOR_LEN;
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.render_pandoc_request(ptr0, len0, ptr1, len1, !isLikeNone(source_date_epoch), isLikeNone(source_date_epoch) ? 0 : source_date_epoch, ptr2, len2, ptr3, len3, isLikeNone(abort_signal) ? 0 : addToExternrefTable0(abort_signal), isLikeNone(options) ? 0 : addToExternrefTable0(options));;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} path
 * @param {JsUserGrammars | null} [user_grammars]
 * @returns {Promise<string>}
 */
export function render_printable(path, user_grammars) {
    const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    let ptr1 = 0;
    if (!isLikeNone(user_grammars)) {
        _assertClass(user_grammars, JsUserGrammars);
        ptr1 = user_grammars.__destroy_into_raw();
    }
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.render_printable(ptr0, len0, ptr1);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} path
 * @param {JsUserGrammars | null} [user_grammars]
 * @returns {Promise<string>}
 */
export function render_qmd(path, user_grammars) {
    const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    let ptr1 = 0;
    if (!isLikeNone(user_grammars)) {
        _assertClass(user_grammars, JsUserGrammars);
        ptr1 = user_grammars.__destroy_into_raw();
    }
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.render_qmd(ptr0, len0, ptr1);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} content
 * @param {string} _template_bundle
 * @param {JsUserGrammars | null} [user_grammars]
 * @returns {Promise<string>}
 */
export function render_qmd_content(content, _template_bundle, user_grammars) {
    const ptr0 = passStringToWasm0(content, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len0 = WASM_VECTOR_LEN;
    const ptr1 = passStringToWasm0(_template_bundle, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
    const len1 = WASM_VECTOR_LEN;
    let ptr2 = 0;
    if (!isLikeNone(user_grammars)) {
        _assertClass(user_grammars, JsUserGrammars);
        ptr2 = user_grammars.__destroy_into_raw();
    }
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.render_qmd_content(ptr0, len0, ptr1, len1, ptr2);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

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
 * @param {string} path
 * @param {any | null} [options]
 * @returns {string}
 */
export function resolve_pandoc_formats(path, options) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.resolve_pandoc_formats(ptr0, len0, isLikeNone(options) ? 0 : addToExternrefTable0(options));;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Check if SASS compilation is available.
 *
 * # Returns
 * `true` if SASS compilation is available, `false` otherwise.
 * @returns {boolean}
 */
export function sass_available() {
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.sass_available();;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret !== 0;
}

/**
 * Get the name of the SASS compiler being used.
 *
 * # Returns
 * The compiler name (e.g., "dart-sass") or null if not available.
 * @returns {string | undefined}
 */
export function sass_compiler_name() {
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.sass_compiler_name();;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    let v1;
    if (ret[0] !== 0) {
        v1 = getStringFromWasm0(ret[0], ret[1]).slice();
        wasm.__wbindgen_free(ret[0], ret[1] * 1, 1);
    }
    return v1;
}

/**
 * Test function: create a Lua VM and run a simple script.
 * Returns the result string or an error message.
 * @param {string} script
 * @returns {string}
 */
export function test_lua(script) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(script, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.test_lua(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Test entry point: validates that mlua's `async` feature works on wasm32.
 * Returns "ok:async_result" on success or "error:<msg>" on failure.
 * @returns {Promise<string>}
 */
export function test_lua_async() {
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.test_lua_async();;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    return ret;
}

/**
 * Basic unwind test — no Lua, just catch_unwind.
 * @returns {string}
 */
export function test_unwind() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.test_unwind();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * The first line of the `.typ` a `post: compile_typst` request compiles:
 * pins the document date to `source_date_epoch` (seconds, UTC) so the PDF
 * does not depend on the clock. Empty when the epoch is out of range.
 * @param {number} source_date_epoch
 * @returns {string}
 */
export function typst_date_prelude(source_date_epoch) {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.typst_date_prelude(source_date_epoch);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Add a binary file to the virtual filesystem.
 *
 * # Arguments
 * * `path` - File path
 * * `content` - File content as bytes (Uint8Array from JS)
 *
 * # Returns
 * JSON: `{ "success": true }` or `{ "success": false, "error": "..." }`
 * @param {string} path
 * @param {Uint8Array} content
 * @returns {string}
 */
export function vfs_add_binary_file(path, content) {
    let deferred3_0;
    let deferred3_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        const ptr1 = passArray8ToWasm0(content, wasm.__wbindgen_malloc);
        const len1 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.vfs_add_binary_file(ptr0, len0, ptr1, len1);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred3_0 = ret[0];
        deferred3_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred3_0, deferred3_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Add a text file to the virtual filesystem.
 *
 * # Arguments
 * * `path` - File path (e.g., "index.qmd" or "chapters/intro.qmd")
 * * `content` - File content as UTF-8 string
 *
 * # Returns
 * JSON: `{ "success": true }` or `{ "success": false, "error": "..." }`
 * @param {string} path
 * @param {string} content
 * @returns {string}
 */
export function vfs_add_file(path, content) {
    let deferred3_0;
    let deferred3_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        const ptr1 = passStringToWasm0(content, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len1 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.vfs_add_file(ptr0, len0, ptr1, len1);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred3_0 = ret[0];
        deferred3_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred3_0, deferred3_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @returns {string}
 */
export function vfs_clear() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.vfs_clear();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Get the current runtime metadata.
 *
 * # Returns
 * JSON: `{ "success": true, "content": "..." }` with YAML string,
 * or `{ "success": true, "content": null }` if no metadata is set
 * @returns {string}
 */
export function vfs_get_runtime_metadata() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.vfs_get_runtime_metadata();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * List all files in the virtual filesystem.
 *
 * # Returns
 * JSON: `{ "success": true, "files": ["path1", "path2", ...] }`
 * @returns {string}
 */
export function vfs_list_files() {
    let deferred1_0;
    let deferred1_1;
    try {
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.vfs_list_files();;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred1_0 = ret[0];
        deferred1_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred1_0, deferred1_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} path
 * @returns {string}
 */
export function vfs_read_binary_file(path) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.vfs_read_binary_file(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Read a text file from the virtual filesystem.
 *
 * # Arguments
 * * `path` - File path to read
 *
 * # Returns
 * JSON: `{ "success": true, "content": "..." }` or `{ "success": false, "error": "..." }`
 * @param {string} path
 * @returns {string}
 */
export function vfs_read_file(path) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.vfs_read_file(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

/**
 * Remove a file from the virtual filesystem.
 *
 * # Arguments
 * * `path` - File path to remove
 *
 * # Returns
 * JSON: `{ "success": true }` or `{ "success": false, "error": "File not found" }`
 * @param {string} path
 * @returns {string}
 */
export function vfs_remove_file(path) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(path, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.vfs_remove_file(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}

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
 * @param {string} yaml
 * @returns {string}
 */
export function vfs_set_runtime_metadata(yaml) {
    let deferred2_0;
    let deferred2_1;
    try {
        const ptr0 = passStringToWasm0(yaml, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
        const len0 = WASM_VECTOR_LEN;
        let ret;
        __wbg_termination_guard();
        try {
            ret = wasm.vfs_set_runtime_metadata(ptr0, len0);;
        } catch(e) {
            __wbg_handle_catch(e);
        }
        deferred2_0 = ret[0];
        deferred2_1 = ret[1];
        return getStringFromWasm0(ret[0], ret[1]);
    } finally {
        __wbg_termination_guard();
        try {
            wasm.__wbindgen_free(deferred2_0, deferred2_1, 1);
        } catch(e) {
            __wbg_handle_catch(e);
        }
    }
}
import * as import1 from "/src/wasm-js-bridge/sass.js"
import * as import2 from "/src/wasm-js-bridge/rasterize.js"

function __wbg_get_imports() {
    const import0 = {
        __proto__: null,
        __wbg___wbindgen_boolean_get_c0f3f60bac5a78d1: function(arg0) {
            const v = arg0;
            const ret = typeof(v) === 'boolean' ? v : undefined;
            return isLikeNone(ret) ? 0xFFFFFF : ret ? 1 : 0;
        },
        __wbg___wbindgen_debug_string_5398f5bb970e0daa: function(arg0, arg1) {
            const ret = debugString(arg1);
            const ptr1 = passStringToWasm0(ret, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
            const len1 = WASM_VECTOR_LEN;
            getDataViewMemory0().setInt32(arg0 + 4 * 1, len1, true);
            getDataViewMemory0().setInt32(arg0 + 4 * 0, ptr1, true);
        },
        __wbg___wbindgen_is_falsy_30906e697739fcc2: function(arg0) {
            const ret = !arg0;
            return ret;
        },
        __wbg___wbindgen_is_function_3c846841762788c1: function(arg0) {
            const ret = typeof(arg0) === 'function';
            return ret;
        },
        __wbg___wbindgen_is_null_0b605fc6b167c56f: function(arg0) {
            const ret = arg0 === null;
            return ret;
        },
        __wbg___wbindgen_is_object_781bc9f159099513: function(arg0) {
            const val = arg0;
            const ret = typeof(val) === 'object' && val !== null;
            return ret;
        },
        __wbg___wbindgen_is_undefined_52709e72fb9f179c: function(arg0) {
            const ret = arg0 === undefined;
            return ret;
        },
        __wbg___wbindgen_panic_error_1bf6d8b40c6eefa1: function(arg0) {
            const ret = new PanicError(arg0);
            return ret;
        },
        __wbg___wbindgen_rethrow_5d3a9250cec92549: function(arg0) {
            throw new WebAssembly.Exception(__wbindgen_wrapped_jstag, [arg0]);
        },
        __wbg___wbindgen_string_get_395e606bd0ee4427: function(arg0, arg1) {
            const obj = arg1;
            const ret = typeof(obj) === 'string' ? obj : undefined;
            var ptr1 = isLikeNone(ret) ? 0 : passStringToWasm0(ret, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
            var len1 = WASM_VECTOR_LEN;
            getDataViewMemory0().setInt32(arg0 + 4 * 1, len1, true);
            getDataViewMemory0().setInt32(arg0 + 4 * 0, ptr1, true);
        },
        __wbg___wbindgen_throw_6ddd609b62940d55: function(arg0, arg1) {
            throw new WebAssembly.Exception(__wbindgen_wrapped_jstag, [new Error(getStringFromWasm0(arg0, arg1))]);
        },
        __wbg__wbg_cb_unref_6b5b6b8576d35cb1: function(arg0) {
            arg0._wbg_cb_unref();
        },
        __wbg_call_2d781c1f4d5c0ef8: function(arg0, arg1, arg2) {
            const ret = arg0.call(arg1, arg2);
            return ret;
        },
        __wbg_call_dcc2662fa17a72cf: function(arg0, arg1, arg2, arg3) {
            const ret = arg0.call(arg1, arg2, arg3);
            return ret;
        },
        __wbg_call_e133b57c9155d22c: function(arg0, arg1) {
            const ret = arg0.call(arg1);
            return ret;
        },
        __wbg_call_f858478a02f9600f: function(arg0, arg1, arg2, arg3, arg4) {
            const ret = arg0.call(arg1, arg2, arg3, arg4);
            return ret;
        },
        __wbg_close_ab55423854e61546: function(arg0) {
            arg0.close();
        },
        __wbg_error_a6fa202b58aa1cd3: function(arg0, arg1) {
            let deferred0_0;
            let deferred0_1;
            try {
                deferred0_0 = arg0;
                deferred0_1 = arg1;
                console.error(getStringFromWasm0(arg0, arg1));
            } finally {
                __wbg_termination_guard();
                try {
                    wasm.__wbindgen_free(deferred0_0, deferred0_1, 1);
                } catch(e) {
                    __wbg_handle_catch(e);
                }
            }
        },
        __wbg_from_4bdf88943703fd48: function(arg0) {
            const ret = Array.from(arg0);
            return ret;
        },
        __wbg_getTime_1dad7b5386ddd2d9: function(arg0) {
            const ret = arg0.getTime();
            return ret;
        },
        __wbg_get_3ef1eba1850ade27: function(arg0, arg1) {
            const ret = Reflect.get(arg0, arg1);
            return ret;
        },
        __wbg_get_unchecked_329cfe50afab7352: function(arg0, arg1) {
            const ret = arg0[arg1 >>> 0];
            return ret;
        },
        __wbg_instanceof_Error_4691a5b466e32a80: function(arg0) {
            let result;
            try {
                result = arg0 instanceof Error;
            } catch (_) {
                result = false;
            }
            const ret = result;
            return ret;
        },
        __wbg_isArray_33b91feb269ff46e: function(arg0) {
            const ret = Array.isArray(arg0);
            return ret;
        },
        __wbg_join_afd47b856f3d83c7: function(arg0, arg1, arg2) {
            const ret = arg0.join(getStringFromWasm0(arg1, arg2));
            return ret;
        },
        __wbg_jsCacheClearNamespace_6f725148ced98a81: function(arg0, arg1) {
            const ret = jsCacheClearNamespace(getStringFromWasm0(arg0, arg1));
            return ret;
        },
        __wbg_jsCacheDelete_a643ae126d69d865: function(arg0, arg1, arg2, arg3) {
            const ret = jsCacheDelete(getStringFromWasm0(arg0, arg1), getStringFromWasm0(arg2, arg3));
            return ret;
        },
        __wbg_jsCacheGet_30d5194040b355d3: function(arg0, arg1, arg2, arg3) {
            const ret = jsCacheGet(getStringFromWasm0(arg0, arg1), getStringFromWasm0(arg2, arg3));
            return ret;
        },
        __wbg_jsCacheSet_5c03a46f0a746324: function(arg0, arg1, arg2, arg3, arg4) {
            const ret = jsCacheSet(getStringFromWasm0(arg0, arg1), getStringFromWasm0(arg2, arg3), arg4);
            return ret;
        },
        __wbg_jsCompileSass_c9675f4878ede329: function(arg0, arg1, arg2, arg3, arg4, arg5) {
            const ret = jsCompileSass(getStringFromWasm0(arg0, arg1), getStringFromWasm0(arg2, arg3), getStringFromWasm0(arg4, arg5));
            return ret;
        },
        __wbg_jsFetchUrlHardened_51c66933043e93c8: function(arg0, arg1, arg2, arg3, arg4) {
            const ret = jsFetchUrlHardened(getStringFromWasm0(arg0, arg1), arg2, arg3, arg4);
            return ret;
        },
        __wbg_jsFetchUrl_f8b80c5f340e4d3b: function(arg0, arg1) {
            const ret = jsFetchUrl(getStringFromWasm0(arg0, arg1));
            return ret;
        },
        __wbg_jsRasterizeSvg_b06b49b0805c0dd9: function(arg0, arg1, arg2, arg3) {
            const ret = jsRasterizeSvg(getArrayU8FromWasm0(arg0, arg1), arg2, arg3);
            return ret;
        },
        __wbg_keys_ab0d051a1c55236d: function(arg0) {
            const ret = Object.keys(arg0);
            return ret;
        },
        __wbg_length_b3416cf66a5452c8: function(arg0) {
            const ret = arg0.length;
            return ret;
        },
        __wbg_length_ea16607d7b61445b: function(arg0) {
            const ret = arg0.length;
            return ret;
        },
        __wbg_message_00d63f20c41713dd: function(arg0) {
            const ret = arg0.message;
            return ret;
        },
        __wbg_name_ecf53d5e050a495d: function(arg0) {
            const ret = arg0.name;
            return ret;
        },
        __wbg_new_0_1dcafdf5e786e876: function() {
            const ret = new Date();
            return ret;
        },
        __wbg_new_227d7c05414eb861: function() {
            const ret = new Error();
            return ret;
        },
        __wbg_new_5f486cdf45a04d78: function(arg0) {
            const ret = new Uint8Array(arg0);
            return ret;
        },
        __wbg_new_a70fbab9066b301f: function() {
            const ret = new Array();
            return ret;
        },
        __wbg_new_ab79df5bd7c26067: function() {
            const ret = new Object();
            return ret;
        },
        __wbg_new_d098e265629cd10f: function(arg0, arg1) {
            try {
                var state0 = {a: arg0, b: arg1};
                var cb0 = (arg0, arg1) => {
                    const a = state0.a;
                    state0.a = 0;
                    try {
                        return wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke___js_sys_fbda59d598b635af___Function_fn_wasm_bindgen_e6dd3b72b8528407___JsValue_____wasm_bindgen_e6dd3b72b8528407___sys__Undefined___js_sys_fbda59d598b635af___Function_fn_wasm_bindgen_e6dd3b72b8528407___JsValue_____wasm_bindgen_e6dd3b72b8528407___sys__Undefined_______true_(a, state0.b, arg0, arg1);
                    } finally {
                        state0.a = a;
                    }
                };
                const ret = new Promise(cb0);
                return ret;
            } finally {
                state0.a = state0.b = 0;
            }
        },
        __wbg_new_f7708ba82c4c12f6: function() {
            const ret = new MessageChannel();
            return ret;
        },
        __wbg_new_from_slice_22da9388ac046e50: function(arg0, arg1) {
            const ret = new Uint8Array(getArrayU8FromWasm0(arg0, arg1));
            return ret;
        },
        __wbg_now_0920ccbea41ace31: function() {
            const ret = performance.now();
            return ret;
        },
        __wbg_now_16f0c993d5dd6c27: function() {
            const ret = Date.now();
            return ret;
        },
        __wbg_parse_e9eddd2a82c706eb: function(arg0, arg1) {
            const ret = JSON.parse(getStringFromWasm0(arg0, arg1));
            return ret;
        },
        __wbg_port1_869a7ef90538dbdf: function(arg0) {
            const ret = arg0.port1;
            return ret;
        },
        __wbg_port2_947a51b8ba00adc9: function(arg0) {
            const ret = arg0.port2;
            return ret;
        },
        __wbg_postMessage_c89a8b5edbf59ad0: function(arg0, arg1) {
            arg0.postMessage(arg1);
        },
        __wbg_prototypesetcall_d62e5099504357e6: function(arg0, arg1, arg2) {
            Uint8Array.prototype.set.call(getArrayU8FromWasm0(arg0, arg1), arg2);
        },
        __wbg_push_e87b0e732085a946: function(arg0, arg1) {
            const ret = arg0.push(arg1);
            return ret;
        },
        __wbg_queueMicrotask_0c399741342fb10f: function(arg0) {
            const ret = arg0.queueMicrotask;
            return ret;
        },
        __wbg_queueMicrotask_a082d78ce798393e: function(arg0) {
            queueMicrotask(arg0);
        },
        __wbg_resolve_ae8d83246e5bcc12: function(arg0) {
            const ret = Promise.resolve(arg0);
            return ret;
        },
        __wbg_set_7eaa4f96924fd6b3: function(arg0, arg1, arg2) {
            const ret = Reflect.set(arg0, arg1, arg2);
            return ret;
        },
        __wbg_set_onmessage_f939f8b6d08ca76b: function(arg0, arg1) {
            arg0.onmessage = arg1;
        },
        __wbg_stack_3b0d974bbf31e44f: function(arg0, arg1) {
            const ret = arg1.stack;
            const ptr1 = passStringToWasm0(ret, wasm.__wbindgen_malloc, wasm.__wbindgen_realloc);
            const len1 = WASM_VECTOR_LEN;
            getDataViewMemory0().setInt32(arg0 + 4 * 1, len1, true);
            getDataViewMemory0().setInt32(arg0 + 4 * 0, ptr1, true);
        },
        __wbg_static_accessor_GLOBAL_8adb955bd33fac2f: function() {
            const ret = typeof global === 'undefined' ? null : global;
            return isLikeNone(ret) ? 0 : addToExternrefTable0(ret);
        },
        __wbg_static_accessor_GLOBAL_THIS_ad356e0db91c7913: function() {
            const ret = typeof globalThis === 'undefined' ? null : globalThis;
            return isLikeNone(ret) ? 0 : addToExternrefTable0(ret);
        },
        __wbg_static_accessor_SELF_f207c857566db248: function() {
            const ret = typeof self === 'undefined' ? null : self;
            return isLikeNone(ret) ? 0 : addToExternrefTable0(ret);
        },
        __wbg_static_accessor_WINDOW_bb9f1ba69d61b386: function() {
            const ret = typeof window === 'undefined' ? null : window;
            return isLikeNone(ret) ? 0 : addToExternrefTable0(ret);
        },
        __wbg_stringify_5ae93966a84901ac: function(arg0) {
            const ret = JSON.stringify(arg0);
            return ret;
        },
        __wbg_then_098abe61755d12f6: function(arg0, arg1) {
            const ret = arg0.then(arg1);
            return ret;
        },
        __wbg_then_9e335f6dd892bc11: function(arg0, arg1, arg2) {
            const ret = arg0.then(arg1, arg2);
            return ret;
        },
        __wbindgen_cast_0000000000000001: function(arg0, arg1) {
            // Cast intrinsic for `Closure(Closure { dtor_idx: 18, function: Function { arguments: [], shim_idx: 19, ret: Unit, inner_ret: Some(Unit) }, mutable: true }) -> Externref`.
            const ret = makeMutClosure(arg0, arg1, wasm.wasm_bindgen_e6dd3b72b8528407___closure__destroy___dyn_core_7fba4988cc51665f___ops__function__FnMut_____Output_______, wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke_______true_);
            return ret;
        },
        __wbindgen_cast_0000000000000002: function(arg0, arg1) {
            // Cast intrinsic for `Closure(Closure { dtor_idx: 625, function: Function { arguments: [Externref], shim_idx: 191, ret: Result(Unit), inner_ret: Some(Result(Unit)) }, mutable: true }) -> Externref`.
            const ret = makeMutClosure(arg0, arg1, wasm.wasm_bindgen_e6dd3b72b8528407___closure__destroy___dyn_core_7fba4988cc51665f___ops__function__FnMut__wasm_bindgen_e6dd3b72b8528407___JsValue____Output___core_7fba4988cc51665f___result__Result_____wasm_bindgen_e6dd3b72b8528407___JsError___, wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke___wasm_bindgen_e6dd3b72b8528407___JsValue__core_7fba4988cc51665f___result__Result_____wasm_bindgen_e6dd3b72b8528407___JsError___true_);
            return ret;
        },
        __wbindgen_cast_0000000000000003: function(arg0) {
            // Cast intrinsic for `F64 -> Externref`.
            const ret = arg0;
            return ret;
        },
        __wbindgen_cast_0000000000000004: function(arg0, arg1) {
            // Cast intrinsic for `Ref(String) -> Externref`.
            const ret = getStringFromWasm0(arg0, arg1);
            return ret;
        },
        __wbindgen_init_externref_table: function() {
            const table = wasm.__wbindgen_externrefs;
            const offset = table.grow(4);
            table.set(0, undefined);
            table.set(offset + 0, undefined);
            table.set(offset + 1, null);
            table.set(offset + 2, true);
            table.set(offset + 3, false);
        },
        __wbindgen_jstag: WebAssembly.JSTag,
        __wbindgen_wrapped_jstag: __wbindgen_wrapped_jstag,
    };
    return {
        __proto__: null,
        "./wasm_quarto_hub_client_bg.js": import0,
        "/src/wasm-js-bridge/sass.js": import1,
        "/src/wasm-js-bridge/rasterize.js": import2,
    };
}

const __wbindgen_wrapped_jstag = new WebAssembly.Tag({ parameters: ['externref'] });


let __wbg_terminated_addr;


function __wbg_termination_guard() {
    __wbg_terminated_addr ??= wasm.__instance_terminated.value / 4;
    if (getInt32ArrayMemory0()[__wbg_terminated_addr]) {
        throw new Error('Module terminated');
    }
}


function __wbg_handle_catch(e) {
    if (e instanceof WebAssembly.Exception && e.is(__wbindgen_wrapped_jstag)) {
        throw e.getArg(__wbindgen_wrapped_jstag, 0);
    }
    getInt32ArrayMemory0()[__wbg_terminated_addr] = 1;
    throw e;
}
function wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke_______true_(arg0, arg1) {
    __wbg_termination_guard();
    try {
        wasm.wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke_______true_(arg0, arg1);
    } catch(e) {
        __wbg_handle_catch(e);
    }
}

function wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke___wasm_bindgen_e6dd3b72b8528407___JsValue__core_7fba4988cc51665f___result__Result_____wasm_bindgen_e6dd3b72b8528407___JsError___true_(arg0, arg1, arg2) {
    let ret;
    __wbg_termination_guard();
    try {
        ret = wasm.wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke___wasm_bindgen_e6dd3b72b8528407___JsValue__core_7fba4988cc51665f___result__Result_____wasm_bindgen_e6dd3b72b8528407___JsError___true_(arg0, arg1, arg2);;
    } catch(e) {
        __wbg_handle_catch(e);
    }
    if (ret[1]) {
        throw takeFromExternrefTable0(ret[0]);
    }
}

function wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke___js_sys_fbda59d598b635af___Function_fn_wasm_bindgen_e6dd3b72b8528407___JsValue_____wasm_bindgen_e6dd3b72b8528407___sys__Undefined___js_sys_fbda59d598b635af___Function_fn_wasm_bindgen_e6dd3b72b8528407___JsValue_____wasm_bindgen_e6dd3b72b8528407___sys__Undefined_______true_(arg0, arg1, arg2, arg3) {
    __wbg_termination_guard();
    try {
        wasm.wasm_bindgen_e6dd3b72b8528407___convert__closures_____invoke___js_sys_fbda59d598b635af___Function_fn_wasm_bindgen_e6dd3b72b8528407___JsValue_____wasm_bindgen_e6dd3b72b8528407___sys__Undefined___js_sys_fbda59d598b635af___Function_fn_wasm_bindgen_e6dd3b72b8528407___JsValue_____wasm_bindgen_e6dd3b72b8528407___sys__Undefined_______true_(arg0, arg1, arg2, arg3);
    } catch(e) {
        __wbg_handle_catch(e);
    }
}

const JsUserGrammarsFinalization = (typeof FinalizationRegistry === 'undefined')
    ? { register: () => {}, unregister: () => {} }
    : new FinalizationRegistry(ptr => wasm.__wbg_jsusergrammars_free(ptr >>> 0, 1));

function addToExternrefTable0(obj) {
    const idx = wasm.__externref_table_alloc();
    wasm.__wbindgen_externrefs.set(idx, obj);
    return idx;
}

function _assertClass(instance, klass) {
    if (!(instance instanceof klass)) {
        throw new Error(`expected instance of ${klass.name}`);
    }
}

const CLOSURE_DTORS = (typeof FinalizationRegistry === 'undefined')
    ? { register: () => {}, unregister: () => {} }
    : new FinalizationRegistry(state => state.dtor(state.a, state.b));

function debugString(val) {
    // primitive types
    const type = typeof val;
    if (type == 'number' || type == 'boolean' || val == null) {
        return  `${val}`;
    }
    if (type == 'string') {
        return `"${val}"`;
    }
    if (type == 'symbol') {
        const description = val.description;
        if (description == null) {
            return 'Symbol';
        } else {
            return `Symbol(${description})`;
        }
    }
    if (type == 'function') {
        const name = val.name;
        if (typeof name == 'string' && name.length > 0) {
            return `Function(${name})`;
        } else {
            return 'Function';
        }
    }
    // objects
    if (Array.isArray(val)) {
        const length = val.length;
        let debug = '[';
        if (length > 0) {
            debug += debugString(val[0]);
        }
        for(let i = 1; i < length; i++) {
            debug += ', ' + debugString(val[i]);
        }
        debug += ']';
        return debug;
    }
    // Test for built-in
    const builtInMatches = /\[object ([^\]]+)\]/.exec(toString.call(val));
    let className;
    if (builtInMatches && builtInMatches.length > 1) {
        className = builtInMatches[1];
    } else {
        // Failed to match the standard '[object ClassName]'
        return toString.call(val);
    }
    if (className == 'Object') {
        // we're a user defined class or Object
        // JSON.stringify avoids problems with cycles, and is generally much
        // easier than looping through ownProperties of `val`.
        try {
            return 'Object(' + JSON.stringify(val) + ')';
        } catch (_) {
            return 'Object';
        }
    }
    // errors
    if (val instanceof Error) {
        return `${val.name}: ${val.message}\n${val.stack}`;
    }
    // TODO we could test for more things here, like `Set`s and `Map`s.
    return className;
}

function getArrayU8FromWasm0(ptr, len) {
    ptr = ptr >>> 0;
    return getUint8ArrayMemory0().subarray(ptr / 1, ptr / 1 + len);
}

let cachedDataViewMemory0 = null;
function getDataViewMemory0() {
    if (cachedDataViewMemory0 === null || cachedDataViewMemory0.buffer.detached === true || (cachedDataViewMemory0.buffer.detached === undefined && cachedDataViewMemory0.buffer !== wasm.memory.buffer)) {
        cachedDataViewMemory0 = new DataView(wasm.memory.buffer);
    }
    return cachedDataViewMemory0;
}

let cachedInt32ArrayMemory0 = null;
function getInt32ArrayMemory0() {
    if (cachedInt32ArrayMemory0 === null || cachedInt32ArrayMemory0.byteLength === 0) {
        cachedInt32ArrayMemory0 = new Int32Array(wasm.memory.buffer);
    }
    return cachedInt32ArrayMemory0;
}

function getStringFromWasm0(ptr, len) {
    ptr = ptr >>> 0;
    return decodeText(ptr, len);
}

let cachedUint8ArrayMemory0 = null;
function getUint8ArrayMemory0() {
    if (cachedUint8ArrayMemory0 === null || cachedUint8ArrayMemory0.byteLength === 0) {
        cachedUint8ArrayMemory0 = new Uint8Array(wasm.memory.buffer);
    }
    return cachedUint8ArrayMemory0;
}

function isLikeNone(x) {
    return x === undefined || x === null;
}

function makeMutClosure(arg0, arg1, dtor, f) {
    const state = { a: arg0, b: arg1, cnt: 1, dtor };
    const real = (...args) => {

        // First up with a closure we increment the internal reference
        // count. This ensures that the Rust closure environment won't
        // be deallocated while we're invoking it.
        state.cnt++;
        const a = state.a;
        state.a = 0;
        try {
            return f(a, state.b, ...args);
        } finally {
            state.a = a;
            real._wbg_cb_unref();
        }
    };
    real._wbg_cb_unref = () => {
        if (--state.cnt === 0) {
            state.dtor(state.a, state.b);
            state.a = 0;
            CLOSURE_DTORS.unregister(state);
        }
    };
    CLOSURE_DTORS.register(real, state, state);
    return real;
}

class PanicError extends Error {}
Object.defineProperty(PanicError.prototype, 'name', {
    value: PanicError.name,
});

function passArray8ToWasm0(arg, malloc) {
    const ptr = malloc(arg.length * 1, 1) >>> 0;
    getUint8ArrayMemory0().set(arg, ptr / 1);
    WASM_VECTOR_LEN = arg.length;
    return ptr;
}

function passArrayJsValueToWasm0(array, malloc) {
    const ptr = malloc(array.length * 4, 4) >>> 0;
    for (let i = 0; i < array.length; i++) {
        const add = addToExternrefTable0(array[i]);
        getDataViewMemory0().setUint32(ptr + 4 * i, add, true);
    }
    WASM_VECTOR_LEN = array.length;
    return ptr;
}

function passStringToWasm0(arg, malloc, realloc) {
    if (realloc === undefined) {
        const buf = cachedTextEncoder.encode(arg);
        const ptr = malloc(buf.length, 1) >>> 0;
        getUint8ArrayMemory0().subarray(ptr, ptr + buf.length).set(buf);
        WASM_VECTOR_LEN = buf.length;
        return ptr;
    }

    let len = arg.length;
    let ptr = malloc(len, 1) >>> 0;

    const mem = getUint8ArrayMemory0();

    let offset = 0;

    for (; offset < len; offset++) {
        const code = arg.charCodeAt(offset);
        if (code > 0x7F) break;
        mem[ptr + offset] = code;
    }
    if (offset !== len) {
        if (offset !== 0) {
            arg = arg.slice(offset);
        }
        ptr = realloc(ptr, len, len = offset + arg.length * 3, 1) >>> 0;
        const view = getUint8ArrayMemory0().subarray(ptr + offset, ptr + len);
        const ret = cachedTextEncoder.encodeInto(arg, view);

        offset += ret.written;
        ptr = realloc(ptr, len, offset, 1) >>> 0;
    }

    WASM_VECTOR_LEN = offset;
    return ptr;
}

function takeFromExternrefTable0(idx) {
    const value = wasm.__wbindgen_externrefs.get(idx);
    wasm.__externref_table_dealloc(idx);
    return value;
}

let cachedTextDecoder = new TextDecoder('utf-8', { ignoreBOM: true, fatal: true });
cachedTextDecoder.decode();
const MAX_SAFARI_DECODE_BYTES = 2146435072;
let numBytesDecoded = 0;
function decodeText(ptr, len) {
    numBytesDecoded += len;
    if (numBytesDecoded >= MAX_SAFARI_DECODE_BYTES) {
        cachedTextDecoder = new TextDecoder('utf-8', { ignoreBOM: true, fatal: true });
        cachedTextDecoder.decode();
        numBytesDecoded = len;
    }
    return cachedTextDecoder.decode(getUint8ArrayMemory0().subarray(ptr, ptr + len));
}

const cachedTextEncoder = new TextEncoder();

if (!('encodeInto' in cachedTextEncoder)) {
    cachedTextEncoder.encodeInto = function (arg, view) {
        const buf = cachedTextEncoder.encode(arg);
        view.set(buf);
        return {
            read: arg.length,
            written: buf.length
        };
    };
}

let WASM_VECTOR_LEN = 0;

let wasmModule, wasm;
function __wbg_finalize_init(instance, module) {
    wasm = instance.exports;
    wasmModule = module;
    cachedDataViewMemory0 = null;
    cachedInt32ArrayMemory0 = null;
    cachedUint8ArrayMemory0 = null;
    wasm.__wbindgen_start();
    return wasm;
}

async function __wbg_load(module, imports) {
    if (typeof Response === 'function' && module instanceof Response) {
        if (typeof WebAssembly.instantiateStreaming === 'function') {
            try {
                return await WebAssembly.instantiateStreaming(module, imports);
            } catch (e) {
                const validResponse = module.ok && expectedResponseType(module.type);

                if (validResponse && module.headers.get('Content-Type') !== 'application/wasm') {
                    console.warn("`WebAssembly.instantiateStreaming` failed because your server does not serve Wasm with `application/wasm` MIME type. Falling back to `WebAssembly.instantiate` which is slower. Original error:\n", e);

                } else { throw e; }
            }
        }

        const bytes = await module.arrayBuffer();
        return await WebAssembly.instantiate(bytes, imports);
    } else {
        const instance = await WebAssembly.instantiate(module, imports);

        if (instance instanceof WebAssembly.Instance) {
            return { instance, module };
        } else {
            return instance;
        }
    }

    function expectedResponseType(type) {
        switch (type) {
            case 'basic': case 'cors': case 'default': return true;
        }
        return false;
    }
}

function initSync(module) {
    if (wasm !== undefined) return wasm;


    if (module !== undefined) {
        if (Object.getPrototypeOf(module) === Object.prototype) {
            ({module} = module)
        } else {
            console.warn('using deprecated parameters for `initSync()`; pass a single object instead')
        }
    }

    const imports = __wbg_get_imports();
    if (!(module instanceof WebAssembly.Module)) {
        module = new WebAssembly.Module(module);
    }
    const instance = new WebAssembly.Instance(module, imports);
    return __wbg_finalize_init(instance, module);
}

async function __wbg_init(module_or_path) {
    if (wasm !== undefined) return wasm;


    if (module_or_path !== undefined) {
        if (Object.getPrototypeOf(module_or_path) === Object.prototype) {
            ({module_or_path} = module_or_path)
        } else {
            console.warn('using deprecated parameters for the initialization function; pass a single object instead')
        }
    }

    if (module_or_path === undefined) {
        module_or_path = new URL('wasm_quarto_hub_client_bg.wasm', import.meta.url);
    }
    const imports = __wbg_get_imports();

    if (typeof module_or_path === 'string' || (typeof Request === 'function' && module_or_path instanceof Request) || (typeof URL === 'function' && module_or_path instanceof URL)) {
        module_or_path = fetch(module_or_path);
    }

    const { instance, module } = await __wbg_load(await module_or_path, imports);

    return __wbg_finalize_init(instance, module);
}

export { initSync, __wbg_init as default };
