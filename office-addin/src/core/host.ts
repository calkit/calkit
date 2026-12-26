/**
 * What the add-in needs from the app a presentation is edited in, so the
 * same task pane and updating can drive PowerPoint now, and Google Slides,
 * through the hub, later.
 */
import type { Picture } from "./figures";
import type { Component, FileSource, LinkProject } from "./tags";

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
  /** What its file was when it was put there, if that's recorded. */
  source?: FileSource | null;
}

/** A shape as the app identifies it. */
export type ShapeId = Pick<LinkedShape, "id" | "slideId">;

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
  findLinkedShapes(): Promise<{ linked: LinkedShape[]; bad: BadLink[] }>;
  /** Each returns the shape it's in. */
  insertFigure(tag: string, picture: Picture): Promise<ShapeId>;
  insertValue(tag: string, text: string): Promise<ShapeId>;
  insertTable(tag: string, rows: string[][]): Promise<ShapeId>;
  /**
   * Put a value at the cursor in a sentence, returning null if it could
   * only type a marker there for Calkit to fill in, e.g., on export.
   */
  insertInlineValue(tag: string, text: string): Promise<ShapeId | null>;
  /** Each returns whether it changed anything. */
  updateFigure(shape: LinkedShape, picture: Picture): Promise<boolean>;
  updateValue(shape: LinkedShape, text: string): Promise<boolean>;
  updateTable(shape: LinkedShape, rows: string[][]): Promise<boolean>;
  /** Record what the file a shape's link names was, kept with the shape. */
  recordSource(shape: ShapeId, tag: string, source: FileSource): Promise<void>;
  /**
   * The project the presentation was last updated in, saved with it where
   * anyone reading it can see, e.g., a document property, with an empty
   * hub if it was saved before links named one.
   */
  getProject(): Promise<LinkProject | null>;
  setProject(project: LinkProject | null): Promise<void>;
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
  getSelectedLinks(): Promise<LinkedShape[]>;
  /** Call back whenever the selection changes. */
  onSelectionChanged(handler: () => void): void;
}
