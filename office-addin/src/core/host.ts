/**
 * What the add-in needs from the app a presentation is edited in, so the
 * same task pane and updating can drive PowerPoint now, and Google Slides,
 * through the hub, later.
 */
import type { Picture } from "./figures";
import type { Component, LinkProject } from "./tags";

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
  /** Whether it's a table, since a result can be in one or in text. */
  isTable?: boolean;
  /**
   * For a value in a sentence, which of its shape's recorded values it is,
   * and its text and where, as recorded.
   */
  inline?: { index: number; text: string; start: number };
}

/** A shape by where it is, as Calkit's CLI names one. */
export interface ShapeRef {
  slideNumber: number;
  /** Its name, and which of the slide's shapes with that name it is. */
  name: string;
  index: number;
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
  /**
   * The linked shapes, with links to the projects in `local` read as links
   * to the one holding the presentation.
   */
  findLinkedShapes(
    local: LinkProject[],
  ): Promise<{ linked: LinkedShape[]; bad: BadLink[] }>;
  insertFigure(tag: string, picture: Picture): Promise<void>;
  insertValue(tag: string, text: string): Promise<void>;
  /**
   * Put a value at the cursor in a sentence, returning false if it could
   * only type a marker there for Calkit to fill in, e.g., on export.
   */
  insertInlineValue(tag: string, text: string): Promise<boolean>;
  insertTable(tag: string, rows: string[][]): Promise<void>;
  /** Each returns whether it changed anything. */
  updateFigure(shape: LinkedShape, picture: Picture): Promise<boolean>;
  updateValue(shape: LinkedShape, text: string): Promise<boolean>;
  updateTable(shape: LinkedShape, rows: string[][]): Promise<boolean>;
  /**
   * The project the presentation was last updated in, saved with it where
   * anyone reading it can see, e.g., a document property, with an empty
   * hub if it was saved before links named one.
   */
  getProject(): Promise<LinkProject | null>;
  setProject(project: LinkProject | null): Promise<void>;
  /**
   * What the files the presentation shows were when it was last filled,
   * as JSON, as `calkit.presentations.get_sources` gives them, or null.
   */
  getSources(): Promise<string | null>;
  setSources(json: string): Promise<void>;
  /** Where the presentation is saved, e.g., a local path, if it's known. */
  getDocumentUrl(): string | null;
  /** The presentation as it's open, unsaved changes included, base64. */
  getContent(): Promise<string>;
  /** Link a shape to what it shows, or a value in its text, by where. */
  linkShape(
    shape: ShapeRef,
    tag: string,
    inline?: { text: string; start: number },
  ): Promise<void>;
  /** The linked shapes selected now. */
  getSelectedLinks(local: LinkProject[]): Promise<LinkedShape[]>;
  /** Call back whenever the selection changes. */
  onSelectionChanged(handler: () => void): void;
}
