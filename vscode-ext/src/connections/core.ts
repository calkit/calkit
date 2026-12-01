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

// Somewhere outside the project holding copies of some components, kept in
// sync, e.g., an Overleaf project
export type ConnectionSystem = {
  id: string;
  kind: string;
  path?: string;
  url?: string;
  components: string[];
};

export type ConnectionGraph = {
  nodes: ConnectionNode[];
  edges: { source: string; target: string }[];
  systems?: ConnectionSystem[];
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
  // A copy is a component as an external system holds it
  role: "component" | "source" | "copy";
  // The frame a copy is in
  frame?: string;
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
  // Between a component and a copy of it, rather than what's made and used
  sync?: boolean;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
};

// An external system, drawn around the copies it holds
export type Frame = {
  id: string;
  kind: string;
  url?: string;
  x: number;
  y: number;
  width: number;
  height: number;
};

export type Layout = {
  boxes: Box[];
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
        for (const part of shown) {
          box.rows.push({
            id: prefix + part.id,
            role: part.role === "input" ? "input" : "output",
            kind: part.kind,
            label: part.label,
            y: rowY,
            missing: !!part.missing,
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
      const box = getBox(node, MARGIN + column * (BOX_WIDTH + COLUMN_GAP), y);
      for (const row of box.rows) {
        rowById.set(row.id, row);
      }
      boxes.push(box);
      boxById.set(box.id, box);
      y += box.height + BOX_GAP;
    }
    height = Math.max(height, y - BOX_GAP + MARGIN);
  }
  // Each external system is a frame right of the project, around a copy of
  // each component it holds, which lists only what the component shows
  const frames: Frame[] = [];
  const syncs: Wire[] = [];
  let frameY = MARGIN;
  const frameX = MARGIN + nColumns * (BOX_WIDTH + COLUMN_GAP);
  for (const system of nColumns > 0 ? graph.systems ?? [] : []) {
    let y = frameY + FRAME_TITLE_HEIGHT;
    for (const id of system.components) {
      const node = byId.get(id);
      const original = boxById.get(id);
      if (!node || !original) {
        continue;
      }
      const copy = getBox(node, frameX + FRAME_PADDING, y, system.id);
      boxes.push(copy);
      syncs.push({
        source: original.id,
        target: copy.id,
        sync: true,
        x1: original.x + original.width,
        y1: original.y + HEADER_HEIGHT / 2,
        x2: copy.x,
        y2: copy.y + HEADER_HEIGHT / 2,
      });
      y += copy.height + BOX_GAP;
    }
    if (y === frameY + FRAME_TITLE_HEIGHT) {
      continue;
    }
    const frame: Frame = {
      id: system.id,
      kind: system.kind,
      url: system.url,
      x: frameX,
      y: frameY,
      width: BOX_WIDTH + 2 * FRAME_PADDING,
      height: y - BOX_GAP + FRAME_PADDING - frameY,
    };
    frames.push(frame);
    frameY += frame.height + BOX_GAP;
    height = Math.max(height, frameY - BOX_GAP + MARGIN);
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
    wires: [...wires.values(), ...syncs],
    frames,
    width:
      nColumns === 0
        ? 0
        : 2 * MARGIN +
          nColumns * BOX_WIDTH +
          (nColumns - 1) * COLUMN_GAP +
          (frames.length > 0 ? COLUMN_GAP + BOX_WIDTH + 2 * FRAME_PADDING : 0),
    height,
    nMissing: getMissingNodes(graph).length,
  };
}
