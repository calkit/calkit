/**
 * Lays out a project's components and the connections between them, as
 * `calkit describe connections --json` gives them, into boxes and wires to
 * draw. Pure, with no vscode imports, so any view can use it.
 */

export type ConnectionNode = {
  id: string;
  role: "component" | "output" | "input" | "source";
  kind: string;
  label: string;
  path?: string;
  key?: string;
  parent?: string;
  stage?: string;
  system?: string;
  url?: string;
  origin?: string;
  origin_description?: string;
  missing?: boolean;
  // Imported from somewhere only described, so nobody else can check it
  unchecked?: boolean;
  line?: number;
  context?: string;
  suggested_source?: string;
  // The name of the environment a component runs in
  environment?: string;
  // Where an output is kept, i.e., "git" or "dvc", if it says
  storage?: string;
};

// Somewhere outside the project it's kept in: one holding copies of some
// components, kept in sync, e.g., an Overleaf project, or storage its files
// or environments go to when saved, e.g., a Git repo or Docker registry
export type ConnectionSystem = {
  id: string;
  kind: string;
  role?: "copy" | "storage";
  label?: string;
  path?: string;
  url?: string;
  components?: string[];
  // Ids of the environments whose images a registry holds
  environments?: string[];
  holds?: string;
  // Which kinds of storage it is, i.e., "git" and "dvc"
  storages?: string[];
  // The id of the storage that passes things on to it, e.g., the hub
  via?: string;
  // What sends things there, starting with what saves everything
  commands?: string[];
  n_files_to_push?: number;
  files_to_push?: string[];
  never_synced?: boolean;
};

export type ConnectionEnvironment = {
  id: string;
  name: string;
  kind: string;
  // Whether it runs stages on another machine, e.g., a cluster
  remote?: boolean;
  components: string[];
};

// What the project is for, with the ids of the nodes that are its evidence
export type ConnectionQuestion = {
  id: string;
  question: string;
  hypothesis?: string | null;
  answer?: string | null;
  answered?: boolean;
  n_evidence?: number;
  evidence?: string[];
};

export type ConnectionGraph = {
  nodes: ConnectionNode[];
  edges: { source: string; target: string }[];
  systems?: ConnectionSystem[];
  environments?: ConnectionEnvironment[];
  questions?: ConnectionQuestion[];
};

// A line in a component's box: something it shows or makes, or its typed
// numbers together
export type Row = {
  id: string;
  role: "input" | "output" | "typed-numbers";
  kind: string;
  label: string;
  y: number;
  missing: boolean;
  storage?: string;
};

export type Box = {
  id: string;
  // A copy is a component as an external system holds it
  role: "component" | "source" | "copy";
  // The system frame a copy is in
  frame?: string;
  // The id of the environment a component runs in
  environment?: string;
  kind: string;
  label: string;
  x: number;
  y: number;
  width: number;
  height: number;
  collapsed: boolean;
  system?: string;
  url?: string;
  origin?: string;
  originDescription?: string;
  unchecked?: boolean;
  // What a collapsed box says about its parts
  summary: string;
  nMissing: number;
  // Whether a figure, table, or value can be connected into it, i.e., it's
  // a LaTeX document
  accepts?: boolean;
  rows: Row[];
};

export type Wire = {
  source: string;
  target: string;
  // Between a component and a copy of it, rather than what's made and used
  sync?: boolean;
  // Between the project and where it's stored
  store?: boolean;
  // What a sync has left to do, and whether that's anything
  label?: string;
  pending?: boolean;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
};

// Something drawn around or beside boxes: the project, an environment
// around the components that run in it, a system around the copies it
// holds, or storage
export type Frame = {
  id: string;
  // A link is where a copy would go, for a document with none yet
  role: "project" | "environment" | "copy" | "storage" | "link";
  kind: string;
  label?: string;
  url?: string;
  remote?: boolean;
  holds?: string;
  storages?: string[];
  environments?: string[];
  commands?: string[];
  // What a system with copies has waiting to be pushed to it
  files?: string[];
  x: number;
  y: number;
  width: number;
  height: number;
};

// A question, drawn above the components, with the rows and boxes drawn
// for its evidence
export type QuestionCard = {
  id: string;
  lines: string[];
  question: string;
  hypothesis?: string;
  answer?: string;
  answered: boolean;
  nEvidence: number;
  evidence: string[];
  x: number;
  y: number;
  width: number;
  height: number;
};

export type Layout = {
  boxes: Box[];
  questions: QuestionCard[];
  wires: Wire[];
  frames: Frame[];
  width: number;
  height: number;
  nMissing: number;
};

export const BOX_WIDTH = 230;
export const SOURCE_HEIGHT = 30;
export const HEADER_HEIGHT = 34;
export const ROW_HEIGHT = 22;
const SUMMARY_HEIGHT = 22;
const BOX_PADDING = 8;
const COLUMN_GAP = 120;
const BOX_GAP = 22;
const MARGIN = 24;
export const FRAME_TITLE_HEIGHT = 30;
const FRAME_PADDING = 14;
export const ENVIRONMENT_TITLE_HEIGHT = 20;
const ENVIRONMENT_PADDING = 8;
export const STORAGE_HEIGHT = 46;
const VIA_GAP = 60;
// The source of a wire to storage, since all of the project goes there
export const PROJECT_ID = "project";
export const QUESTION_HEIGHT = 58;
const QUESTION_CHARS = 31;

// How many of some things there are, e.g., "2 figures"
export function getCountText(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}

// LaTeX documents no Overleaf project holds a copy of yet
export function getUnlinkedDocuments(graph: ConnectionGraph): ConnectionNode[] {
  const copied = new Set(
    (graph.systems ?? []).flatMap((system) => system.components ?? []),
  );
  return graph.nodes.filter(
    (node) =>
      node.role === "component" &&
      !!node.path?.endsWith(".tex") &&
      !copied.has(node.id),
  );
}

// What's missing an origin: parts of documents and sources nothing made
export function getMissingNodes(graph: ConnectionGraph): ConnectionNode[] {
  return graph.nodes.filter((node) => node.missing);
}

// The numbers typed into a document that the project doesn't compute, which
// are only worth looking over
export function getTypedNumbers(
  graph: ConnectionGraph,
  componentId: string,
): ConnectionNode[] {
  return graph.nodes.filter(
    (node) => node.parent === componentId && node.kind === "typed-number",
  );
}

// Text broken into lines of some length at its spaces, cut short with an
// ellipsis past some number of lines
export function getWrappedLines(
  text: string,
  maxChars: number,
  maxLines: number,
): string[] {
  const lines: string[] = [];
  for (const word of text.split(/\s+/).filter(Boolean)) {
    const last = lines[lines.length - 1];
    if (last !== undefined && `${last} ${word}`.length <= maxChars) {
      lines[lines.length - 1] = `${last} ${word}`;
    } else {
      lines.push(word);
    }
  }
  if (lines.length <= maxLines) {
    return lines;
  }
  const kept = lines.slice(0, maxLines);
  kept[maxLines - 1] =
    kept[maxLines - 1].slice(0, maxChars - 1).trimEnd() + "\u2026";
  return kept;
}

// A name for files and stages from what someone typed, e.g., a title
export function getSlug(text: string): string {
  return (
    text
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "") || "figure"
  );
}

// The paths of data in the project a new figure could plot: datasets, and
// files of a kind that holds data, whether made by a stage or not
export function getDataPaths(graph: ConnectionGraph): string[] {
  const paths = graph.nodes
    .filter(
      (node) =>
        (node.role === "output" || node.role === "source") &&
        node.path !== undefined &&
        node.key === undefined &&
        (node.kind === "dataset" ||
          /\.(csv|tsv|h5|hdf5|parquet|json|nc)$/i.test(node.path)),
    )
    .map((node) => node.path as string);
  return [...new Set(paths)];
}

// A script to start a figure from, as the hub's figure editor writes one:
// it loads each input pandas can read, names the others, and saves the plot
export function getFigureScript(
  inputPaths: string[],
  figurePath: string,
): string {
  const isCsv = (p: string) => /\.(csv|tsv)$/i.test(p);
  const isHdf = (p: string) => /\.(h5|hdf5)$/i.test(p);
  const frames = inputPaths.filter((p) => isCsv(p) || isHdf(p));
  const lines = [
    "import os",
    "",
    "import matplotlib.pyplot as plt",
    "import pandas as pd",
    "",
  ];
  for (const p of inputPaths) {
    const i = frames.indexOf(p);
    if (i < 0) {
      lines.push(`# Input: ${p}`);
      continue;
    }
    const sep = /\.tsv$/i.test(p) ? ', sep="\\t"' : "";
    lines.push(
      `${i === 0 ? "df" : `df${i + 1}`} = pd.${
        isHdf(p) ? "read_hdf" : "read_csv"
      }(${JSON.stringify(p)}${isHdf(p) ? "" : sep})`,
    );
  }
  lines.push("", "fig, ax = plt.subplots(figsize=(5, 3.5))");
  const folder = figurePath.split("/").slice(0, -1).join("/");
  if (frames.length > 0 && frames[0] === inputPaths[0]) {
    lines.push(
      "# Select the columns to plot; df.columns lists them",
      "df.plot(ax=ax)",
    );
  } else {
    lines.push("# Load the data and plot it here");
  }
  lines.push(
    "fig.tight_layout()",
    ...(folder
      ? [`os.makedirs(${JSON.stringify(folder)}, exist_ok=True)`]
      : []),
    `fig.savefig(${JSON.stringify(figurePath)}, dpi=150)`,
    "",
  );
  return lines.join("\n");
}

// A script to start a result from: it loads each input pandas can read,
// names the others, and saves values, each of which a document can cite
export function getResultScript(
  inputPaths: string[],
  resultPath: string,
): string {
  const loads = getFigureScript(inputPaths, "")
    .split("\n")
    .filter((line) => /^(df\d* = |# Input: )/.test(line));
  const hasFrame = loads.some((line) => line.startsWith("df = "));
  return [
    "import json",
    "import os",
    "",
    ...(loads.some((line) => line.includes("pd."))
      ? ["import pandas as pd", ""]
      : []),
    ...loads,
    ...(loads.length > 0 ? [""] : []),
    "# Calculate values here; a document can cite each by its name",
    "results = {",
    hasFrame ? '    "n_rows": len(df),' : '    "value": 1.0,',
    "}",
    `os.makedirs(${JSON.stringify(
      resultPath.split("/").slice(0, -1).join("/") || ".",
    )}, exist_ok=True)`,
    `with open(${JSON.stringify(resultPath)}, "w") as f:`,
    "    json.dump(results, f, indent=2)",
    "",
  ].join("\n");
}

// A LaTeX document to start writing in, with no template, which can show
// things from the project
export function getBlankLatexDocument(title: string): string {
  return [
    "\\documentclass{article}",
    "\\usepackage{graphicx}",
    "\\usepackage{calkit}",
    "",
    `\\title{${title.replace(/[\\{}%&#$_^~]/g, (c) => `\\${c}`)}}`,
    "",
    "\\begin{document}",
    "",
    "\\maketitle",
    "",
    "\\end{document}",
    "",
  ].join("\n");
}

// The LaTeX that shows something from the project in a document, by its
// path in the project, with calkit.sty's commands, or nothing for a kind
// they can't show. A value needs the name it has in its file.
export function getCkSnippet(
  node: Pick<ConnectionNode, "kind" | "path" | "key">,
): string | undefined {
  if (!node.path) {
    return undefined;
  }
  const label = getSlug(
    (node.path.split("/").pop() ?? node.path).replace(/\.[^.]+$/, ""),
  );
  if (node.key) {
    // A notebook's values are cited by the notebook
    const notebook = node.path.match(
      /^\.calkit\/notebooks\/outputs\/(.+\.ipynb)\/values\.json$/,
    );
    return `\\ckvalue{${notebook ? notebook[1] : node.path}}{${node.key}}`;
  }
  if (node.kind === "figure" || /\.(png|jpe?g|pdf|eps)$/i.test(node.path)) {
    return [
      "\\begin{figure}",
      "  \\centering",
      `  \\ckfigure[width=\\linewidth]{${node.path}}`,
      "  \\caption{}",
      `  \\label{fig:${label}}`,
      "\\end{figure}",
    ].join("\n");
  }
  if (node.path.endsWith(".tex")) {
    return [
      "\\begin{table}",
      "  \\centering",
      `  \\cktable{${node.path}}`,
      "  \\caption{}",
      `  \\label{tab:${label}}`,
      "\\end{table}",
    ].join("\n");
  }
  return undefined;
}

// A LaTeX document with something added after a line, counted from zero,
// or else at its end, loading calkit.sty if it doesn't yet, and the lines
// the addition is on, to select it
export function insertIntoDocument(
  text: string,
  snippet: string,
  afterLine?: number,
): { text: string; startLine: number; endLine: number } {
  // Kept as the file has them
  const eol = text.includes("\r\n") ? "\r\n" : "\n";
  const lines = text.split(/\r?\n/);
  const end = lines.findIndex((line) => /^\s*\\end\{document\}/.test(line));
  const begin = lines.findIndex((line) => /^\s*\\begin\{document\}/.test(line));
  // Only in the body, which a cursor in the preamble isn't
  let at = end >= 0 ? end : lines.length;
  if (afterLine !== undefined && afterLine >= begin && afterLine < at) {
    at = afterLine + 1;
  }
  const added = snippet.split("\n");
  // A block gets a blank line either side; a value goes on its own line
  const block = added.length > 1;
  const before = block && at > 0 && lines[at - 1].trim() !== "" ? [""] : [];
  const after = block && (lines[at] ?? "").trim() !== "" ? [""] : [];
  lines.splice(at, 0, ...before, ...added, ...after);
  let startLine = at + before.length;
  const loads = lines.some((line) =>
    /^[^%]*\\usepackage(\[[^\]]*\])?\{[^}]*\bcalkit\b[^}]*\}/.test(line),
  );
  // A file with no class is one a document inputs, which loads it
  const hasClass = lines.some((line) => /^\s*\\documentclass\b/.test(line));
  if (!loads && hasClass) {
    // After the last package loaded, or else the class
    let last = -1;
    lines.forEach((line, i) => {
      if (
        (begin < 0 || i < begin) &&
        /^\s*\\(usepackage|documentclass)\b/.test(line)
      ) {
        last = i;
      }
    });
    lines.splice(last + 1, 0, "\\usepackage{calkit}");
    startLine += 1;
  }
  return {
    text: lines.join(eol),
    startLine,
    endLine: startLine + added.length - 1,
  };
}

/**
 * The part of a graph some components need, e.g., a paper's: them and
 * everything upstream of them, with each component's parts, and the
 * systems, environments, and questions about what's left.
 */
export function getUpstreamGraph(
  graph: ConnectionGraph,
  ids: readonly string[],
): ConnectionGraph {
  const byId = new Map(graph.nodes.map((node) => [node.id, node]));
  const parts = new Map<string, ConnectionNode[]>();
  for (const node of graph.nodes) {
    if (node.parent) {
      parts.set(node.parent, [...(parts.get(node.parent) ?? []), node]);
    }
  }
  const usedBy = new Map<string, string[]>();
  for (const edge of graph.edges) {
    usedBy.set(edge.target, [...(usedBy.get(edge.target) ?? []), edge.source]);
  }
  // A node brings its component, with all its parts, and what it uses
  const kept = new Set<string>();
  const queue = [...ids];
  while (queue.length) {
    const id = queue.pop() as string;
    const node = byId.get(id);
    if (!node || kept.has(id)) {
      continue;
    }
    kept.add(id);
    if (node.parent) {
      queue.push(node.parent);
    }
    queue.push(...(parts.get(id) ?? []).map((part) => part.id));
    queue.push(...(usedBy.get(id) ?? []));
  }
  const keep = (list: string[] = []) => list.filter((id) => kept.has(id));
  return {
    nodes: graph.nodes.filter((node) => kept.has(node.id)),
    edges: graph.edges.filter(
      (edge) => kept.has(edge.source) && kept.has(edge.target),
    ),
    // Only systems holding copies of what's kept, not where it's stored
    systems: (graph.systems ?? [])
      .filter((system) => keep(system.components).length)
      .map((system) => ({ ...system, components: keep(system.components) })),
    environments: (graph.environments ?? [])
      .filter((environment) => keep(environment.components).length)
      .map((environment) => ({
        ...environment,
        components: keep(environment.components),
      })),
    questions: (graph.questions ?? [])
      .filter((question) => keep(question.evidence).length)
      .map((question) => ({
        ...question,
        evidence: keep(question.evidence),
        n_evidence: keep(question.evidence).length,
      })),
  };
}

// Lay components out in columns, left to right from what's made first to
// what shows it, each a box listing what it shows and makes unless collapsed
export function getLayout(
  graph: ConnectionGraph,
  collapsed: ReadonlySet<string> = new Set(),
): Layout {
  const byId = new Map(graph.nodes.map((node) => [node.id, node]));
  // The box a node is drawn in
  const getBoxId = (id: string): string | undefined => {
    const node = byId.get(id);
    if (!node) {
      return undefined;
    }
    return node.role === "component" || node.role === "source"
      ? node.id
      : node.parent;
  };
  const tops = graph.nodes.filter(
    (node) => node.role === "component" || node.role === "source",
  );
  // Connections between boxes
  const upstream = new Map<string, Set<string>>();
  const downstream = new Map<string, Set<string>>();
  for (const edge of graph.edges) {
    const from = getBoxId(edge.source);
    const to = getBoxId(edge.target);
    if (!from || !to || from === to) {
      continue;
    }
    upstream.set(to, (upstream.get(to) ?? new Set()).add(from));
    downstream.set(from, (downstream.get(from) ?? new Set()).add(to));
  }
  // A component's column is one past the furthest thing it uses
  const columns = new Map<string, number>();
  const visiting = new Set<string>();
  const getColumn = (id: string): number => {
    const known = columns.get(id);
    if (known !== undefined) {
      return known;
    }
    // A cycle can't happen in a pipeline, but mustn't hang a view of one
    if (visiting.has(id)) {
      return 0;
    }
    visiting.add(id);
    let column = 0;
    for (const from of upstream.get(id) ?? []) {
      column = Math.max(column, getColumn(from) + 1);
    }
    visiting.delete(id);
    columns.set(id, column);
    return column;
  };
  for (const node of tops) {
    getColumn(node.id);
  }
  // A source goes right before the first thing that uses it
  for (const node of tops) {
    const users = [...(downstream.get(node.id) ?? [])];
    if (node.role === "source" && users.length > 0) {
      columns.set(
        node.id,
        Math.min(...users.map((id) => columns.get(id) ?? 1)) - 1,
      );
    }
  }
  // A node's box at a point, listing its parts unless it's collapsed, or
  // as the copy of it in an external system's frame
  const getBox = (
    node: ConnectionNode,
    x: number,
    y: number,
    frame?: string,
  ): Box => {
    const parts = graph.nodes.filter((part) => part.parent === node.id);
    const typed = parts.filter((part) => part.kind === "typed-number");
    const listed = parts.filter((part) => part.kind !== "typed-number");
    const inputs = listed.filter((part) => part.role === "input");
    const outputs = listed.filter((part) => part.role === "output");
    const nMissing =
      listed.filter((part) => part.missing).length + (node.missing ? 1 : 0);
    const isCollapsed = collapsed.has(node.id);
    // A copy's ids are its own, under its system's
    const prefix = frame === undefined ? "" : `${frame}|`;
    const shown = frame === undefined ? [...inputs, ...outputs] : inputs;
    const summary = [
      inputs.length > 0 ? `shows ${inputs.length}` : "",
      outputs.length > 0 && frame === undefined
        ? `makes ${outputs.length}`
        : "",
    ]
      .filter(Boolean)
      .join(", ");
    const box: Box = {
      id: prefix + node.id,
      role:
        frame !== undefined
          ? "copy"
          : node.role === "source"
          ? "source"
          : "component",
      frame,
      kind: node.kind,
      label: node.label,
      x,
      y,
      width: BOX_WIDTH,
      height: SOURCE_HEIGHT,
      collapsed: isCollapsed,
      system: node.system,
      url: node.url,
      origin: node.origin,
      originDescription: node.origin_description,
      unchecked: node.unchecked,
      summary,
      nMissing,
      accepts:
        (frame === undefined &&
          node.role === "component" &&
          node.path?.endsWith(".tex")) ||
        undefined,
      rows: [],
    };
    if (node.role === "component") {
      box.height = HEADER_HEIGHT;
      if (isCollapsed) {
        box.height += summary || nMissing > 0 ? SUMMARY_HEIGHT : 0;
      } else {
        let rowY = y + HEADER_HEIGHT;
        for (const part of shown) {
          box.rows.push({
            id: prefix + part.id,
            role: part.role === "input" ? "input" : "output",
            kind: part.kind,
            label: part.label,
            y: rowY,
            missing: !!part.missing,
            storage: part.storage,
          });
          rowY += ROW_HEIGHT;
        }
        if (typed.length > 0 && frame === undefined) {
          box.rows.push({
            id: `${node.id}:typed-numbers`,
            role: "typed-numbers",
            kind: "typed-number",
            label: getCountText(typed.length, "typed number"),
            y: rowY,
            missing: false,
          });
          rowY += ROW_HEIGHT;
        }
        box.height = rowY - y + (box.rows.length > 0 ? BOX_PADDING : 0);
      }
    }
    return box;
  };
  const nColumns = tops.length === 0 ? 0 : Math.max(0, ...columns.values()) + 1;
  const environments = new Map(
    (graph.environments ?? []).map((env) => [env.name, env]),
  );
  const boxes: Box[] = [];
  const boxById = new Map<string, Box>();
  const rowById = new Map<string, Row>();
  const frames: Frame[] = [];
  const left = MARGIN + FRAME_PADDING + ENVIRONMENT_PADDING;
  // Questions go first, in rows across the columns, since they're what the
  // rest is for
  const perRow = Math.max(1, nColumns);
  const asked = nColumns > 0 ? graph.questions ?? [] : [];
  const top =
    MARGIN +
    FRAME_TITLE_HEIGHT +
    Math.ceil(asked.length / perRow) * (QUESTION_HEIGHT + BOX_GAP);
  let bottom = top;
  for (let column = 0; column < nColumns; column++) {
    const inColumn = tops.filter((node) => columns.get(node.id) === column);
    // Ordered by where what they use is, to keep wires short
    const getOrder = (id: string): number => {
      const ys = [...(upstream.get(id) ?? [])]
        .map((from) => boxById.get(from))
        .filter((box): box is Box => box !== undefined)
        .map((box) => box.y + box.height / 2);
      return ys.length > 0
        ? ys.reduce((a, b) => a + b, 0) / ys.length
        : Number.MAX_VALUE;
    };
    const order = new Map(inColumn.map((node) => [node.id, getOrder(node.id)]));
    inColumn.sort((a, b) => (order.get(a.id) ?? 0) - (order.get(b.id) ?? 0));
    // Components that run in one environment go together, in its frame
    const groups: { env?: ConnectionEnvironment; nodes: ConnectionNode[] }[] =
      [];
    for (const node of inColumn) {
      const env = environments.get(node.environment ?? "");
      const group = env && groups.find((g) => g.env === env);
      if (group) {
        group.nodes.push(node);
      } else {
        groups.push({ env, nodes: [node] });
      }
    }
    const x = left + column * (BOX_WIDTH + COLUMN_GAP);
    let y = top;
    for (const group of groups) {
      const groupTop = y;
      y += group.env ? ENVIRONMENT_TITLE_HEIGHT : 0;
      for (const node of group.nodes) {
        const box = getBox(node, x, y);
        box.environment = group.env?.id;
        for (const row of box.rows) {
          rowById.set(row.id, row);
        }
        boxes.push(box);
        boxById.set(box.id, box);
        y += box.height + BOX_GAP;
      }
      if (group.env) {
        y += ENVIRONMENT_PADDING - BOX_GAP;
        frames.push({
          id: `${group.env.id}@${column}`,
          role: "environment",
          kind: group.env.kind,
          label: group.env.name,
          remote: group.env.remote,
          x: x - ENVIRONMENT_PADDING,
          y: groupTop,
          width: BOX_WIDTH + 2 * ENVIRONMENT_PADDING,
          height: y - groupTop,
        });
        y += BOX_GAP;
      }
    }
    bottom = Math.max(bottom, y - BOX_GAP);
  }
  // Everything so far is the project, and what's outside it goes right of
  // it: each system with copies as a frame around a copy of each component
  // it holds, listing only what the component shows, then storage
  const project: Frame = {
    id: PROJECT_ID,
    role: "project",
    kind: "project",
    x: MARGIN,
    y: MARGIN,
    width:
      2 * (FRAME_PADDING + ENVIRONMENT_PADDING) +
      nColumns * BOX_WIDTH +
      (nColumns - 1) * COLUMN_GAP,
    height: 0,
  };
  const outside: Wire[] = [];
  const outsideX = project.x + project.width + COLUMN_GAP;
  const outsideWidth = BOX_WIDTH + 2 * FRAME_PADDING;
  let outsideY = MARGIN;
  let farRight = outsideX + outsideWidth;
  // A document with no copy anywhere gets a place to link one from, above
  // everything else outside the project
  const links: Frame[] = [];
  for (const node of nColumns > 0 ? getUnlinkedDocuments(graph) : []) {
    const original = boxById.get(node.id);
    if (!original) {
      continue;
    }
    const frame: Frame = {
      id: `link:${node.id}`,
      role: "link",
      kind: "overleaf",
      label: node.label,
      x: outsideX,
      y: outsideY,
      width: outsideWidth,
      height: STORAGE_HEIGHT,
    };
    links.push(frame);
    outside.push({
      source: original.id,
      target: frame.id,
      sync: true,
      x1: original.x + original.width,
      y1: original.y + HEADER_HEIGHT / 2,
      x2: frame.x,
      y2: frame.y + frame.height / 2,
    });
    outsideY += frame.height + BOX_GAP;
  }
  frames.push(...links);
  for (const system of nColumns > 0 ? graph.systems ?? [] : []) {
    const frame: Frame = {
      id: system.id,
      role: system.role === "storage" ? "storage" : "copy",
      kind: system.kind,
      label: system.label,
      url: system.url,
      holds: system.holds,
      storages: system.storages,
      environments: system.environments,
      commands: system.commands,
      files: system.files_to_push,
      x: outsideX,
      y: outsideY,
      width: outsideWidth,
      height: STORAGE_HEIGHT,
    };
    const via = frames.find((f) => f.id === system.via);
    if (frame.role === "storage" && via) {
      // Storage reached through other storage goes right of it, in a
      // stack starting beside it
      const stacked = frames.filter((f) => f.x > via.x && f.y >= via.y);
      frame.x = via.x + via.width + VIA_GAP;
      frame.y = via.y + stacked.length * (STORAGE_HEIGHT + BOX_GAP);
      farRight = Math.max(farRight, frame.x + frame.width);
      project.height = Math.max(
        project.height,
        frame.y + frame.height - MARGIN,
      );
      outside.push({
        source: via.id,
        target: frame.id,
        store: true,
        x1: via.x + via.width,
        y1: via.y + via.height / 2,
        x2: frame.x,
        y2: frame.y + frame.height / 2,
      });
      frames.push(frame);
      continue;
    }
    if (frame.role === "storage") {
      outside.push({
        source: PROJECT_ID,
        target: frame.id,
        store: true,
        x1: project.x + project.width,
        y1: frame.y + frame.height / 2,
        x2: frame.x,
        y2: frame.y + frame.height / 2,
      });
    } else {
      let y = outsideY + FRAME_TITLE_HEIGHT;
      const n = system.n_files_to_push;
      for (const id of system.components ?? []) {
        const node = byId.get(id);
        const original = boxById.get(id);
        if (!node || !original) {
          continue;
        }
        const copy = getBox(node, outsideX + FRAME_PADDING, y, system.id);
        boxes.push(copy);
        outside.push({
          source: original.id,
          target: copy.id,
          sync: true,
          label: system.never_synced
            ? "never synced"
            : n === undefined
            ? undefined
            : n > 0
            ? `${n} to push`
            : "nothing to push",
          pending: system.never_synced || (n ?? 0) > 0,
          x1: original.x + original.width,
          y1: original.y + HEADER_HEIGHT / 2,
          x2: copy.x,
          y2: copy.y + HEADER_HEIGHT / 2,
        });
        y += copy.height + BOX_GAP;
      }
      if (y === outsideY + FRAME_TITLE_HEIGHT) {
        continue;
      }
      frame.height = y - BOX_GAP + FRAME_PADDING - outsideY;
    }
    frames.push(frame);
    outsideY += frame.height + BOX_GAP;
  }
  // Evidence lights up where it's drawn: its row, or its box when folded
  const questions: QuestionCard[] = asked.map((q, i) => ({
    id: q.id,
    lines: getWrappedLines(q.question, QUESTION_CHARS, 2),
    question: q.question,
    hypothesis: q.hypothesis ?? undefined,
    answer: q.answer ?? undefined,
    answered: !!q.answered,
    nEvidence: q.n_evidence ?? q.evidence?.length ?? 0,
    evidence: (q.evidence ?? [])
      .map((id) => (rowById.has(id) ? id : getBoxId(id)))
      .filter(
        (id): id is string =>
          id !== undefined && (rowById.has(id) || boxById.has(id)),
      ),
    x: left + (i % perRow) * (BOX_WIDTH + COLUMN_GAP),
    y:
      MARGIN +
      FRAME_TITLE_HEIGHT +
      Math.floor(i / perRow) * (QUESTION_HEIGHT + BOX_GAP),
    width: BOX_WIDTH,
    height: QUESTION_HEIGHT,
  }));
  const hasOutside = outsideY > MARGIN;
  project.height = Math.max(
    project.height,
    bottom + FRAME_PADDING - MARGIN,
    outsideY - BOX_GAP - MARGIN,
  );
  if (nColumns > 0) {
    frames.unshift(project);
  }
  // A wire runs between rows, or between boxes where a row isn't listed
  const wires = new Map<string, Wire>();
  for (const edge of graph.edges) {
    const from = boxById.get(getBoxId(edge.source) ?? "");
    const to = boxById.get(getBoxId(edge.target) ?? "");
    if (!from || !to) {
      continue;
    }
    const fromRow = rowById.get(edge.source);
    const toRow = rowById.get(edge.target);
    const headerY = (box: Box) =>
      box.y + (box.role === "source" ? SOURCE_HEIGHT : HEADER_HEIGHT) / 2;
    const wire: Wire = {
      source: fromRow ? edge.source : from.id,
      target: toRow ? edge.target : to.id,
      x1: from.x + from.width,
      y1: fromRow ? fromRow.y + ROW_HEIGHT / 2 : headerY(from),
      x2: to.x,
      y2: toRow ? toRow.y + ROW_HEIGHT / 2 : headerY(to),
    };
    wires.set(`${wire.source}\n${wire.target}`, wire);
  }
  return {
    boxes,
    questions,
    wires: [...wires.values(), ...outside],
    frames,
    width:
      nColumns === 0
        ? 0
        : project.x +
          project.width +
          (hasOutside ? farRight - project.x - project.width : 0) +
          MARGIN,
    height: nColumns === 0 ? 0 : project.y + project.height + MARGIN,
    nMissing: getMissingNodes(graph).length,
  };
}
