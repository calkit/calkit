# Home

Calkit connects your documents to your calculations and collaborators.
Instead of manually running notebooks or scripts on your laptop or HPC cluster,
uploading figures and copy/pasting numbers
into Overleaf every time they change,
plug them in to a Calkit project and keep them in sync automatically.
In other words, make your research
[_single-button reproducible_](https://doi.org/10.1190/1.1822162).

Since Calkit integrates many different tools and platforms
used throughout the research lifecycle,
team members of all kinds and levels of software engineering
expertise can contribute effectively
via the command line interface (CLI),
Overleaf, Microsoft Word, Google Docs,
or the [Calkit Hub](https://calkit.io) without fragmentation or silos.
AI coding agents become more trustworthy collaborators
as they build inside the same framework and tools,
improving the ability to understand, verify, and validate their work.

## Compatibility

The following computing and analysis tools
can be connected to the following writing and presentation tools
and formats:

<table>
  <thead>
    <tr>
      <th>Computation and analysis</th>
      <th>Writing and presentation</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>
        <ul>
          <li>Python (uv, venv, Pixi, Conda)</li>
          <li>R (renv, Pixi, Conda)</li>
          <li>Julia</li>
          <li>MATLAB</li>
          <li>SLURM</li>
          <li>PBS</li>
          <li>Jupyter Notebook</li>
          <li>Docker</li>
          <li>Nix</li>
        </ul>
      </td>
      <td>
        <ul>
          <li>LaTeX (local and Overleaf)</li>
          <li>Word (docx)</li>
          <li>Quarto</li>
          <li>MyST</li>
          <li>Typst</li>
          <li>PowerPoint (pptx)</li>
          <li>Google Slides</li>
          <li>Markdown</li>
        </ul>
      </td>
    </tr>
  </tbody>
</table>

## Features

- [Research questions and answers](questions.md) as a high-level view
  of a project.
  Each answer cites its evidence, with numbers read from results files
  rather than typed in, and leads back through the pipeline to the code and
  data behind it.
  Answers whose evidence has changed are flagged,
  and people can sign off on answers, with sign-offs that lapse when the
  evidence moves,
  so a project can be checked a little at a time as the work goes,
  rather than all at once at the end.
- A simplified [version control](version-control.md)
  interface that unifies Git and DVC (Data Version Control),
  so everything can be kept in the same project repository.
  This way, code doesn't need to be siloed away from other
  important artifacts like datasets, models, figures, or article PDFs,
  allowing you to work on all parts of a project without hopping around to
  different tools.
- [Computational environment management](environments.md) with support for
  many languages and environment managers: Conda, Docker, uv, Julia, renv,
  and more.
  No need to create and sync environments on your own.
  Calkit will handle them as needed.
- An environment-aware build system or [pipeline](pipeline/index.md) with
  a simple declarative syntax and
  output caching, so you don't need to think about which steps or stages
  need to be rerun after changing any part of the project.
  Simply call `calkit run`.
  Compose your pipeline from many different kinds of stages,
  including simple scripts, commands, Jupyter notebooks, LaTeX, and more.
- Tools to automatically build a reproducible pipeline from work you're
  already doing.
  Run a script, notebook, or LaTeX document with
  [`calkit xr`](pipeline/index.md#automatic-stage-and-environment-detection)
  and it will be added as a pipeline stage,
  with its environment, inputs, and outputs detected automatically.
  This way, an existing project can be made reproducible
  one step at a time.
- A complementary self-hostable and GitHub-integrated
  [hub](https://github.com/calkit/calkit/tree/main/hub)
  web app to facilitate backup, collaboration,
  and sharing throughout the entire research lifecycle.
- [Overleaf integration](overleaf.md), so
  analysis, visualization, and writing can all stay in sync
  (no more manual uploads!).
- Support for running on [high-performance computing (HPC)](hpc.md) systems
  that use PBS or SLURM schedulers.
- Support for automated running with
  [GitHub Actions](tutorials/github-actions.md).
- Extensions for doing all of the above graphically in
  [JupyterLab](jupyterlab.md) and
  [VS Code](https://marketplace.visualstudio.com/items?itemName=Calkit.calkit-vscode).
- A [browser extension](browser-ext/index.md) for collecting references
  directly to BibTeX (optionally synced with Zotero),
  viewing DVC-stored files on GitHub,
  and syncing figures and results with Overleaf directly in Chrome,
  Microsoft Edge, Firefox, and more.
