/**
 * What the add-in needs from the app a presentation is edited in, so the
 * same task pane and syncing can drive PowerPoint now, and Google Slides,
 * through the hub, later.
 */
import type { Picture } from "./figures";
import type { Component } from "./tags";

/** A shape linked to a project's file, as the app identifies it. */
export interface LinkedShape {
  /** The app's ID for the shape, e.g., PowerPoint's shape ID. */
  id: string;
  slideId: string;
  /** Its slide's position, from 1. */
  slideNumber: number;
  name: string;
  tag: string;
  component: Component;
}

/** A shape whose tag can't be used, and why. */
export interface BadLink {
  slideNumber: number;
  name: string;
  error: string;
}

export interface PresentationHost {
  /** What the app can't do, e.g., an old version, or null if nothing. */
  getMissingSupport(): string | null;
  findLinkedShapes(): Promise<{ linked: LinkedShape[]; bad: BadLink[] }>;
  insertFigure(tag: string, picture: Picture): Promise<void>;
  insertValue(tag: string, text: string): Promise<void>;
  /** Type text in a sentence that Calkit fills in, e.g., on export. */
  insertMarker(marker: string): Promise<void>;
  insertTable(tag: string, rows: string[][]): Promise<void>;
  /** Each returns whether it changed anything. */
  updateFigure(shape: LinkedShape, picture: Picture): Promise<boolean>;
  updateValue(shape: LinkedShape, text: string): Promise<boolean>;
  updateTable(shape: LinkedShape, rows: string[][]): Promise<boolean>;
  /**
   * The project the presentation belongs to, saved with it where anyone
   * reading it can see, e.g., a document property.
   */
  getProject(): Promise<{ owner: string; name: string } | null>;
  setProject(project: { owner: string; name: string } | null): Promise<void>;
  /** Where the presentation is saved, e.g., a local path, if it's known. */
  getDocumentUrl(): string | null;
  /** The linked shapes selected now. */
  getSelectedLinks(): Promise<LinkedShape[]>;
  /** Call back whenever the selection changes. */
  onSelectionChanged(handler: () => void): void;
}
