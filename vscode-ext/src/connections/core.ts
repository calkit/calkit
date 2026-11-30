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
  line?: number;
  context?: string;
  suggested_source?: string;
};

export type ConnectionGraph = {
  nodes: ConnectionNode[];
  edges: { source: string; target: string }[];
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
};

export type Box = {
  id: string;
  role: "component" | "source";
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
  // What a collapsed box says about its parts
  summary: string;
  nMissing: number;
  rows: Row[];
};

export type Wire = {
  source: string;
  target: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
};

export type Layout = {
  boxes: Box[];
  wires: Wire[];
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

// How many of some things there are, e.g., "2 figures"
export function getCountText(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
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
  const nColumns = Math.max(0, ...columns.values()) + 1;
  const boxes: Box[] = [];
  const boxById = new Map<string, Box>();
  const rowById = new Map<string, Row>();
  let height = 0;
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
    let y = MARGIN;
    for (const node of inColumn) {
      const parts = graph.nodes.filter((part) => part.parent === node.id);
      const typed = parts.filter((part) => part.kind === "typed-number");
      const listed = parts.filter((part) => part.kind !== "typed-number");
      const inputs = listed.filter((part) => part.role === "input");
      const outputs = listed.filter((part) => part.role === "output");
      const nMissing =
        listed.filter((part) => part.missing).length + (node.missing ? 1 : 0);
      const isCollapsed = collapsed.has(node.id);
      const summary = [
        inputs.length > 0 ? `shows ${inputs.length}` : "",
        outputs.length > 0 ? `makes ${outputs.length}` : "",
      ]
        .filter(Boolean)
        .join(", ");
      const box: Box = {
        id: node.id,
        role: node.role === "source" ? "source" : "component",
        kind: node.kind,
        label: node.label,
        x: MARGIN + column * (BOX_WIDTH + COLUMN_GAP),
        y,
        width: BOX_WIDTH,
        height: SOURCE_HEIGHT,
        collapsed: isCollapsed,
        system: node.system,
        url: node.url,
        origin: node.origin,
        summary,
        nMissing,
        rows: [],
      };
      if (node.role === "component") {
        box.height = HEADER_HEIGHT;
        if (isCollapsed) {
          box.height += summary || nMissing > 0 ? SUMMARY_HEIGHT : 0;
        } else {
          let rowY = y + HEADER_HEIGHT;
          for (const part of [...inputs, ...outputs]) {
            box.rows.push({
              id: part.id,
              role: part.role === "input" ? "input" : "output",
              kind: part.kind,
              label: part.label,
              y: rowY,
              missing: !!part.missing,
            });
            rowY += ROW_HEIGHT;
          }
          if (typed.length > 0) {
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
      for (const row of box.rows) {
        rowById.set(row.id, row);
      }
      boxes.push(box);
      boxById.set(box.id, box);
      y += box.height + BOX_GAP;
    }
    height = Math.max(height, y - BOX_GAP + MARGIN);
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
    wires: [...wires.values()],
    width:
      nColumns === 0
        ? 0
        : 2 * MARGIN + nColumns * BOX_WIDTH + (nColumns - 1) * COLUMN_GAP,
    height,
    nMissing: getMissingNodes(graph).length,
  };
}
