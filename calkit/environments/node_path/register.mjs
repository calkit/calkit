// Loaded with --import, so ES modules find packages on NODE_PATH, as
// CommonJS ones do, and a script anywhere can import an environment's
// packages
import { register } from "node:module";

register("./hooks.mjs", import.meta.url);
