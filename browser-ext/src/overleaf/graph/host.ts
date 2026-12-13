/**
 * What the connections view's shared page script expects of the page that
 * loads it, i.e., the layout's sizes and VS Code's acquireVsCodeApi, given
 * before it's imported.
 */
import {
  BOX_WIDTH,
  ENVIRONMENT_TITLE_HEIGHT,
  FRAME_TITLE_HEIGHT,
  HEADER_HEIGHT,
  ROW_HEIGHT,
  SOURCE_HEIGHT,
} from "../../../../vscode-ext/src/connections/core";

export interface ViewMessage {
  type: string;
  id?: string;
  target?: string;
}

declare global {
  interface Window {
    acquireVsCodeApi?: () => { postMessage: (msg: ViewMessage) => void };
  }
}

let onViewMessage: (msg: ViewMessage) => void = () => undefined;

/** Answer what the view reports, e.g., a click on a box. */
export function setViewHandler(handler: (msg: ViewMessage) => void): void {
  onViewMessage = handler;
}

document.body.dataset.sizes = JSON.stringify({
  boxWidth: BOX_WIDTH,
  header: HEADER_HEIGHT,
  row: ROW_HEIGHT,
  source: SOURCE_HEIGHT,
  frameTitle: FRAME_TITLE_HEIGHT,
  environmentTitle: ENVIRONMENT_TITLE_HEIGHT,
});
window.acquireVsCodeApi = () => ({
  postMessage: (msg) => onViewMessage(msg),
});
