/** Small DOM helpers the task pane builds its views with. */

export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  attrs: Record<string, string> = {},
  children: Array<Node | string> = [],
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "text") {
      node.textContent = value;
    } else {
      node.setAttribute(key, value);
    }
  }
  for (const child of children) {
    node.append(child);
  }
  return node;
}

export function button(
  text: string,
  onClick: () => void | Promise<void>,
  attrs: Record<string, string> = {},
): HTMLButtonElement {
  const node = el("button", { type: "button", text, ...attrs });
  node.addEventListener("click", () => void onClick());
  return node;
}

export function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** Run a callback after typing pauses, e.g., to search as someone types. */
export function debounce<A extends unknown[]>(
  fn: (...args: A) => void,
  ms = 250,
): (...args: A) => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  return (...args: A) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}
