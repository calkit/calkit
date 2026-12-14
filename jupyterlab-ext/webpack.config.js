// Webpack settings merged into JupyterLab's for the extension's build.
module.exports = {
  optimization: {
    // Short chunk names, as production builds use, since development builds'
    // names from module paths make the editable wheel's paths too long for
    // Windows
    chunkIds: "deterministic",
  },
};
