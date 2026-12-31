/**
 * PowerPoint's side of the add-in: finding the shapes a deck links to a
 * project, and putting figures, values, and tables in slides, through
 * Office.js.
 *
 * A shape's link is kept in a hidden tag, leaving its alt text for people,
 * though one in its alt text title, e.g., from an agent, is read first.
 *
 * Office.js can't make or read the field that shows a value in a sentence,
 * so values are recorded in their shape's hidden tags, by text and where
 * they are, which Calkit keeps matching the deck's fields on update.
 */
import {
  encodeBase64,
  fitInBox,
  type Box,
  type Picture,
} from "../core/figures";
import type {
  BadLink,
  LinkedShape,
  PresentationHost,
  ShapeId,
  ShapeRef,
} from "../core/host";
import {
  getBackupName,
  getComponent,
  getProjectUri,
  parseProjectUri,
  type LinkProject,
  getMarker,
  INLINE_VALUES_TAG,
  locateInlineValue,
  readInlineValues,
  COMPONENT_TAG,
  getSourceKey,
  readSources,
  SOURCES_TAG,
  type FileSource,
  readBackupName,
  readTag,
  shiftInlineValues,
  writeInlineValues,
  type InlineValue,
  getLabel,
  TABLE_KINDS,
  TEXT_KINDS,
} from "../core/tags";

// Alt text, which links can come in, came in 1.10, as did resizing tables
// in 1.9, so one check covers everything
// Keep in step with the manifests' Requirements
export const REQUIRED_API = "1.10";
const SETTINGS_PROJECT = "calkit.project";
// The document property naming the project the deck was last updated in,
// e.g., 'calkit://calkit.io/owner/name', which the CLI writes too
const PROJECT_PROPERTY = "calkit-project";
const SHAPE_PROPS =
  "items/id,items/name,items/type,items/altTextTitle,items/altTextDescription";
// The picture's content hash, so an update can skip one already current
const FIGURE_HASH_TAG = "CALKIT_FIGURE_SHA256";
// Shapes that can show a value in their text
const TEXT_SHAPE_TYPES = [
  "TextBox",
  "GeometricShape",
  "Placeholder",
  "Callout",
];
// Placeholders a figure or table can fill, and those a value can
const FIGURE_PLACEHOLDERS = [
  "Body",
  "Content",
  "VerticalContent",
  "Picture",
  "OnlinePicture",
  "Table",
  "Chart",
];
const VALUE_PLACEHOLDERS = [
  "Body",
  "Content",
  "VerticalContent",
  "VerticalBody",
  "Title",
  "CenterTitle",
  "Subtitle",
  "VerticalTitle",
];
// Where something new goes on a slide, in points
const NEW_LEFT = 72;
const NEW_TOP = 72;
const NEW_WIDTH = 360;

async function getHash(base64: string): Promise<string> {
  const bytes = new TextEncoder().encode(base64);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("")
    .toUpperCase();
}

function insertImage(
  picture: Picture,
  left: number,
  top: number,
  width: number,
): Promise<void> {
  return new Promise((resolve, reject) => {
    Office.context.document.setSelectedDataAsync(
      picture.base64,
      {
        coercionType: Office.CoercionType.Image,
        imageLeft: left,
        imageTop: top,
        imageWidth: width,
        imageHeight: (width * picture.height) / picture.width,
      },
      (result) =>
        result.status === Office.AsyncResultStatus.Succeeded
          ? resolve()
          : reject(new Error(result.error.message)),
    );
  });
}

function insertText(text: string): Promise<void> {
  return new Promise((resolve, reject) => {
    Office.context.document.setSelectedDataAsync(
      text,
      { coercionType: Office.CoercionType.Text },
      (result) =>
        result.status === Office.AsyncResultStatus.Succeeded
          ? resolve()
          : reject(new Error(result.error.message)),
    );
  });
}

/** The slide new shapes go on: the first selected one. */
async function getSelectedSlideId(
  context: PowerPoint.RequestContext,
): Promise<string> {
  const slides = context.presentation.getSelectedSlides();
  slides.load("items/id");
  await context.sync();
  if (!slides.items.length) {
    throw new Error("Select a slide");
  }
  return slides.items[0].id;
}

/**
 * Put a picture on a slide and return the new shape's ID, which Office.js
 * doesn't give, so it's found as the one that wasn't there before.
 */
async function addPicture(
  slideId: string,
  picture: Picture,
  left: number,
  top: number,
  width: number,
): Promise<string> {
  const before = await PowerPoint.run(async (context) => {
    context.presentation.setSelectedSlides([slideId]);
    const shapes = context.presentation.slides.getItem(slideId).shapes;
    shapes.load("items/id");
    await context.sync();
    return new Set(shapes.items.map((s) => s.id));
  });
  await insertImage(picture, left, top, width);
  return PowerPoint.run(async (context) => {
    const shapes = context.presentation.slides.getItem(slideId).shapes;
    shapes.load("items/id");
    await context.sync();
    const added = shapes.items.filter((s) => !before.has(s.id));
    if (added.length !== 1) {
      throw new Error("Couldn't find the inserted picture");
    }
    return added[0].id;
  });
}

/** A selected placeholder with nothing in it, which something can fill. */
interface EmptyPlaceholder {
  id: string;
  slideId: string;
  type: string;
  box: Box;
}

/**
 * The selected shape, if it's one placeholder with nothing in it, or null,
 * so nothing someone put in a placeholder is replaced.
 */
async function getEmptyPlaceholder(
  context: PowerPoint.RequestContext,
): Promise<EmptyPlaceholder | null> {
  const shapes = context.presentation.getSelectedShapes();
  shapes.load(
    "items/id,items/type,items/left,items/top,items/width,items/height",
  );
  const slides = context.presentation.getSelectedSlides();
  slides.load("items/id");
  await context.sync();
  const shape = shapes.items[0];
  if (
    shapes.items.length !== 1 ||
    !slides.items.length ||
    shape.type !== "Placeholder"
  ) {
    return null;
  }
  const format = shape.placeholderFormat;
  format.load("type,containedType");
  const frame = shape.textFrame;
  frame.load("hasText");
  try {
    await context.sync();
  } catch {
    return null;
  }
  if (format.containedType !== null || frame.hasText) {
    return null;
  }
  return {
    id: shape.id,
    slideId: slides.items[0].id,
    type: format.type,
    box: {
      left: shape.left,
      top: shape.top,
      width: shape.width,
      height: shape.height,
    },
  };
}

/** The values a shape's hidden tag records in its sentences. */
async function readShapeValues(
  context: PowerPoint.RequestContext,
  shape: PowerPoint.Shape,
): Promise<InlineValue[]> {
  const item = shape.tags.getItemOrNullObject(INLINE_VALUES_TAG);
  item.load("value");
  await context.sync();
  return item.isNullObject ? [] : readInlineValues(item.value);
}

function writeShapeValues(
  shape: PowerPoint.Shape,
  values: InlineValue[],
): void {
  if (values.length) {
    shape.tags.add(INLINE_VALUES_TAG, writeInlineValues(values));
  } else {
    shape.tags.delete(INLINE_VALUES_TAG);
  }
}

/**
 * A shape by where it is: its slide, name, and which of the slide's shapes
 * with that name it is, each group before what's in it, as the CLI counts.
 */
async function findShape(
  context: PowerPoint.RequestContext,
  ref: ShapeRef,
): Promise<PowerPoint.Shape> {
  const slides = context.presentation.slides;
  slides.load("items/id");
  await context.sync();
  const slide = slides.items[ref.slideNumber - 1];
  if (!slide) {
    throw new Error(`There's no slide ${ref.slideNumber}`);
  }
  const order: PowerPoint.Shape[] = [];
  const walk = async (
    shapes: PowerPoint.ShapeCollection | PowerPoint.ShapeScopedCollection,
  ): Promise<void> => {
    shapes.load("items/id,items/name,items/type");
    await context.sync();
    for (const shape of shapes.items) {
      order.push(shape);
      if (shape.type === "Group") {
        await walk(shape.group.shapes);
      }
    }
  };
  await walk(slide.shapes);
  const shape = order.filter((s) => s.name === ref.name)[ref.index];
  if (!shape) {
    throw new Error(`Slide ${ref.slideNumber} has no shape '${ref.name}'`);
  }
  return shape;
}

/** A file Office.js hands over in slices, as one array. */
function readFile(file: Office.File): Promise<Uint8Array> {
  return new Promise((resolve, reject) => {
    const slices: Uint8Array[] = [];
    const next = (index: number): void =>
      file.getSliceAsync(index, (result) => {
        if (result.status !== Office.AsyncResultStatus.Succeeded) {
          file.closeAsync();
          reject(new Error(result.error.message));
          return;
        }
        slices.push(new Uint8Array(result.value.data as number[]));
        if (index + 1 < file.sliceCount) {
          next(index + 1);
          return;
        }
        file.closeAsync();
        const bytes = new Uint8Array(slices.reduce((n, b) => n + b.length, 0));
        let offset = 0;
        for (const slice of slices) {
          bytes.set(slice, offset);
          offset += slice.length;
        }
        resolve(bytes);
      });
    next(0);
  });
}

async function setLink(
  context: PowerPoint.RequestContext,
  shape: PowerPoint.Shape,
  tag: string,
): Promise<void> {
  shape.load("altTextTitle,name");
  await context.sync();
  if (readTag(shape.altTextTitle) !== null) {
    shape.altTextTitle = "";
  }
  shape.tags.add(COMPONENT_TAG, tag);
  shape.name = getBackupName(shape.name, tag);
  await context.sync();
}

/**
 * A shape's link, from its alt text title, else its tag, else its name,
 * once synced.
 */
function readShapeTag(
  shape: PowerPoint.Shape,
  item: PowerPoint.Tag,
): string | null {
  return (
    readTag(shape.altTextTitle) ??
    (item.isNullObject ? null : readTag(item.value)) ??
    readBackupName(shape.name)
  );
}

/** What a shape's hidden tag records about the files it shows, once synced. */
function readShapeSources(item: PowerPoint.Tag): Record<string, FileSource> {
  return item.isNullObject ? {} : readSources(item.value);
}

export class PowerPointHost implements PresentationHost {
  getMissingSupport(): string | null {
    if (
      !Office.context.requirements.isSetSupported("PowerPointApi", REQUIRED_API)
    ) {
      return "Update PowerPoint to use Calkit; it needs Microsoft 365 or PowerPoint on the web";
    }
    return null;
  }

  async findLinkedShapes(): Promise<{
    linked: LinkedShape[];
    bad: BadLink[];
  }> {
    return PowerPoint.run(async (context) => {
      const slides = context.presentation.slides;
      slides.load("items/id");
      await context.sync();
      const linked: LinkedShape[] = [];
      const bad: BadLink[] = [];
      const props = SHAPE_PROPS;
      // Shapes' links and values in sentences, read from their tags once
      // all are found
      const tagged: Array<{
        slideId: string;
        slideNumber: number;
        shape: PowerPoint.Shape;
        link: PowerPoint.Tag;
        item: PowerPoint.Tag | null;
        recorded: PowerPoint.Tag;
      }> = [];
      // Groups are opened level by level, as they're found
      let level: Array<{
        slideId: string;
        slideNumber: number;
        shapes: { items: PowerPoint.Shape[] };
      }> = slides.items.map((slide, i) => {
        const shapes = slide.shapes.load(props);
        return { slideId: slide.id, slideNumber: i + 1, shapes };
      });
      while (level.length) {
        await context.sync();
        const next: typeof level = [];
        for (const { slideId, slideNumber, shapes } of level) {
          for (const shape of shapes.items) {
            if (shape.type === "Group") {
              next.push({
                slideId,
                slideNumber,
                shapes: shape.group.shapes.load(props),
              });
              continue;
            }
            const link = shape.tags.getItemOrNullObject(COMPONENT_TAG);
            link.load("value");
            const item = TEXT_SHAPE_TYPES.includes(shape.type)
              ? shape.tags.getItemOrNullObject(INLINE_VALUES_TAG)
              : null;
            item?.load("value");
            const recorded = shape.tags.getItemOrNullObject(SOURCES_TAG);
            recorded.load("value");
            tagged.push({ slideId, slideNumber, shape, link, item, recorded });
          }
        }
        level = next;
      }
      await context.sync();
      for (const row of tagged) {
        const { slideId, slideNumber, shape, link, item } = row;
        const tag = readShapeTag(shape, link);
        const sources = readShapeSources(row.recorded);
        if (tag === null) {
          if (item === null || item.isNullObject) {
            continue;
          }
          readInlineValues(item.value).forEach((value, index) => {
            const found = { slideNumber, name: shape.name };
            try {
              const component = getComponent(value.tag);
              if (!TEXT_KINDS.includes(component.kind)) {
                throw new Error(
                  `shows ${getLabel(component)} in its text, not a value`,
                );
              }
              linked.push({
                id: shape.id,
                slideId,
                ...found,
                tag: value.tag,
                component,
                inline: { index, text: value.text, start: value.start },
                source: sources[getSourceKey(value.tag)] ?? null,
              });
            } catch (e) {
              bad.push({ ...found, error: (e as Error).message });
            }
          });
          continue;
        }
        const found = { slideNumber, name: shape.name };
        let component;
        try {
          component = getComponent(tag);
        } catch (e) {
          bad.push({ ...found, error: (e as Error).message });
          continue;
        }
        // A result can be shown as either text or a table
        const isTable = shape.type === "Table";
        let fits = false;
        const kinds: string[] = [];
        if (TABLE_KINDS.includes(component.kind)) {
          fits ||= isTable;
          kinds.push("a table");
        }
        if (TEXT_KINDS.includes(component.kind)) {
          fits ||= [
            "TextBox",
            "GeometricShape",
            "Placeholder",
            "Callout",
          ].includes(shape.type);
          kinds.push("a text box or shape with text");
        }
        if (component.kind === "figure") {
          fits = shape.type === "Image";
          kinds.push("a picture");
        }
        if (!fits) {
          bad.push({
            ...found,
            error:
              `shows ${getLabel(component)}, so it should be ` +
              kinds.join(", or "),
          });
          continue;
        }
        linked.push({
          id: shape.id,
          slideId,
          ...found,
          tag,
          component,
          isTable,
          source: sources[getSourceKey(tag)] ?? null,
        });
      }
      return { linked, bad };
    });
  }

  async insertFigure(tag: string, picture: Picture): Promise<ShapeId> {
    // In place of an empty placeholder selected, as big as fits in it
    const placeholder = await PowerPoint.run(getEmptyPlaceholder);
    const fills = placeholder && FIGURE_PLACEHOLDERS.includes(placeholder.type);
    const slideId = fills
      ? placeholder.slideId
      : await PowerPoint.run(getSelectedSlideId);
    const box = fills
      ? fitInBox(placeholder.box, picture.width, picture.height)
      : { left: NEW_LEFT, top: NEW_TOP, width: NEW_WIDTH };
    const id = await addPicture(slideId, picture, box.left, box.top, box.width);
    await PowerPoint.run(async (context) => {
      const shapes = context.presentation.slides.getItem(slideId).shapes;
      const shape = shapes.getItem(id);
      await setLink(context, shape, tag);
      shape.tags.add(FIGURE_HASH_TAG, await getHash(picture.base64));
      if (fills) {
        shapes.getItem(placeholder.id).delete();
      }
      await context.sync();
    });
    return { id, slideId };
  }

  async insertValue(tag: string, text: string): Promise<ShapeId> {
    return PowerPoint.run(async (context) => {
      // In an empty text placeholder selected, which keeps its style
      const placeholder = await getEmptyPlaceholder(context);
      if (placeholder && VALUE_PLACEHOLDERS.includes(placeholder.type)) {
        const shape = context.presentation.slides
          .getItem(placeholder.slideId)
          .shapes.getItem(placeholder.id);
        shape.textFrame.textRange.text = text;
        await setLink(context, shape, tag);
        await context.sync();
        return { id: placeholder.id, slideId: placeholder.slideId };
      }
      const slideId = await getSelectedSlideId(context);
      const shape = context.presentation.slides
        .getItem(slideId)
        .shapes.addTextBox(text, {
          left: NEW_LEFT,
          top: NEW_TOP,
          width: NEW_WIDTH / 2,
          height: 40,
        });
      await setLink(context, shape, tag);
      shape.load("id");
      await context.sync();
      return { id: shape.id, slideId };
    });
  }

  async insertInlineValue(tag: string, text: string): Promise<ShapeId | null> {
    const target = await PowerPoint.run(async (context) => {
      const range = context.presentation.getSelectedTextRangeOrNullObject();
      range.load("start,length");
      const shapes = context.presentation.getSelectedShapes();
      shapes.load("items/id");
      const slides = context.presentation.getSelectedSlides();
      slides.load("items/id");
      await context.sync();
      if (range.isNullObject) {
        throw new Error("Select where in a text box the value goes");
      }
      if (shapes.items.length !== 1 || !slides.items.length) {
        return null;
      }
      return {
        slideId: slides.items[0].id,
        shapeId: shapes.items[0].id,
        start: range.start,
        length: range.length,
      };
    });
    // Without its shape, it can't be recorded, so Calkit fills it later
    if (target === null) {
      await insertText(getMarker(tag));
      return null;
    }
    await insertText(text);
    await PowerPoint.run(async (context) => {
      const shape = context.presentation.slides
        .getItem(target.slideId)
        .shapes.getItem(target.shapeId);
      const end = target.start + target.length;
      // Those it replaced are gone, and those after it move along
      const values = shiftInlineValues(
        (await readShapeValues(context, shape)).filter(
          (v) => v.start < target.start || v.start >= end,
        ),
        end,
        text.length - target.length,
      );
      values.push({ tag, text, start: target.start });
      writeShapeValues(
        shape,
        values.sort((a, b) => a.start - b.start),
      );
      await context.sync();
    });
    return { id: target.shapeId, slideId: target.slideId };
  }

  async insertTable(tag: string, rows: string[][]): Promise<ShapeId> {
    return PowerPoint.run(async (context) => {
      // In place of an empty placeholder selected, as wide as it
      const placeholder = await getEmptyPlaceholder(context);
      const fills =
        placeholder && FIGURE_PLACEHOLDERS.includes(placeholder.type);
      const slideId = fills
        ? placeholder.slideId
        : await getSelectedSlideId(context);
      const shapes = context.presentation.slides.getItem(slideId).shapes;
      const shape = shapes.addTable(rows.length, rows[0].length, {
        values: rows,
        left: fills ? placeholder.box.left : NEW_LEFT,
        top: fills ? placeholder.box.top : NEW_TOP,
        width: fills ? placeholder.box.width : NEW_WIDTH * 1.5,
      });
      await setLink(context, shape, tag);
      shape.load("id");
      if (fills) {
        shapes.getItem(placeholder.id).delete();
      }
      await context.sync();
      return { id: shape.id, slideId };
    });
  }

  async recordSource(
    { id, slideId }: ShapeId,
    tag: string,
    source: FileSource,
  ): Promise<void> {
    await PowerPoint.run(async (context) => {
      const shape = context.presentation.slides
        .getItem(slideId)
        .shapes.getItem(id);
      shape.load("altTextTitle,name");
      const link = shape.tags.getItemOrNullObject(COMPONENT_TAG);
      const recorded = shape.tags.getItemOrNullObject(SOURCES_TAG);
      link.load("value");
      recorded.load("value");
      const values = await readShapeValues(context, shape);
      // What it no longer shows needs no source
      const shapeTag = readShapeTag(shape, link);
      const shown = [shapeTag, ...values.map((v) => v.tag)];
      const keys = shown.flatMap((t) => (t === null ? [] : [getSourceKey(t)]));
      const sources = Object.fromEntries(
        Object.entries(readShapeSources(recorded)).filter(([key]) =>
          keys.includes(key),
        ),
      );
      sources[getSourceKey(tag)] = source;
      shape.tags.add(SOURCES_TAG, JSON.stringify(sources));
      // The tag may be gone, e.g., since LibreOffice saved the deck, or the
      // name not have the link yet
      if (shapeTag !== null) {
        shape.tags.add(COMPONENT_TAG, shapeTag);
        shape.name = getBackupName(shape.name, shapeTag);
      }
      await context.sync();
    });
  }

  async updateFigure(linked: LinkedShape, picture: Picture): Promise<boolean> {
    const hash = await getHash(picture.base64);
    // Its place, size, and stacking, and whether it's already current
    const old = await PowerPoint.run(async (context) => {
      const shape = context.presentation.slides
        .getItem(linked.slideId)
        .shapes.getItem(linked.id);
      shape.load(
        "left,top,width,altTextTitle,altTextDescription,zOrderPosition,name",
      );
      const current = shape.tags.getItemOrNullObject(FIGURE_HASH_TAG);
      current.load("value");
      await context.sync();
      return {
        left: shape.left,
        top: shape.top,
        width: shape.width,
        title: shape.altTextTitle,
        description: shape.altTextDescription,
        zOrder: shape.zOrderPosition,
        name: shape.name,
        hash: current.isNullObject ? null : current.value,
      };
    });
    if (old.hash === hash) {
      return false;
    }
    const id = await addPicture(
      linked.slideId,
      picture,
      old.left,
      old.top,
      old.width,
    );
    await PowerPoint.run(async (context) => {
      const shapes = context.presentation.slides.getItem(linked.slideId).shapes;
      const shape = shapes.getItem(id);
      shape.name = getBackupName(old.name, linked.tag);
      shape.tags.add(COMPONENT_TAG, linked.tag);
      if (old.title && readTag(old.title) === null) {
        shape.altTextTitle = old.title;
      }
      if (old.description) {
        shape.altTextDescription = old.description;
      }
      shape.tags.add(FIGURE_HASH_TAG, hash);
      shapes.getItem(linked.id).delete();
      await context.sync();
      // Back where the old one was in the stack, e.g., behind a label
      shape.load("zOrderPosition");
      await context.sync();
      for (let i = shape.zOrderPosition; i > old.zOrder; i--) {
        shape.setZOrder("SendBackward");
      }
      await context.sync();
    });
    linked.id = id;
    return true;
  }

  async updateValue(linked: LinkedShape, text: string): Promise<boolean> {
    if (linked.inline) {
      return this.updateInlineValue(linked, linked.inline.index, text);
    }
    return PowerPoint.run(async (context) => {
      const shape = context.presentation.slides
        .getItem(linked.slideId)
        .shapes.getItem(linked.id);
      const range = shape.textFrame.textRange;
      range.load("text");
      await context.sync();
      // PowerPoint ends paragraphs with \r, which Python's side writes as \n
      if (range.text.replace(/\r\n?/g, "\n") === text) {
        return false;
      }
      range.text = text;
      await context.sync();
      return true;
    });
  }

  /**
   * Rewrite a value in a sentence where its recorded text still is, or say
   * it was edited rather than write over what someone typed.
   */
  private async updateInlineValue(
    linked: LinkedShape,
    index: number,
    text: string,
  ): Promise<boolean> {
    return PowerPoint.run(async (context) => {
      const shape = context.presentation.slides
        .getItem(linked.slideId)
        .shapes.getItem(linked.id);
      const range = shape.textFrame.textRange;
      range.load("text");
      const values = await readShapeValues(context, shape);
      const value = values[index];
      if (!value || value.tag !== linked.tag) {
        throw new Error("its values changed while updating; update again");
      }
      const at = locateInlineValue(range.text, value);
      if (at < 0) {
        throw new Error(
          `'${value.text}' was edited, so it's no longer linked; insert it again`,
        );
      }
      if (value.text === text && at === value.start) {
        return false;
      }
      if (value.text !== text) {
        range.getSubstring(at, value.text.length).text = text;
      }
      const updated = shiftInlineValues(
        values,
        at + value.text.length,
        text.length - value.text.length,
      );
      updated[index] = { ...value, text, start: at };
      writeShapeValues(shape, updated);
      await context.sync();
      return value.text !== text;
    });
  }

  async updateTable(linked: LinkedShape, rows: string[][]): Promise<boolean> {
    return PowerPoint.run(async (context) => {
      const shape = context.presentation.slides
        .getItem(linked.slideId)
        .shapes.getItem(linked.id);
      shape.load("width");
      const table = shape.getTable();
      table.load("rowCount,columnCount,values");
      await context.sync();
      const nRows = rows.length;
      const nCols = rows[0].length;
      const same =
        table.rowCount === nRows &&
        table.columnCount === nCols &&
        table.values.every((row, r) =>
          row.every((cell, c) => cell === rows[r][c]),
        );
      if (same) {
        return false;
      }
      // Rows and columns added or removed at the end, each new one styled
      // like the last, sharing the table's width if the columns change
      if (nRows > table.rowCount) {
        table.rows.add(null, nRows - table.rowCount);
      } else if (nRows < table.rowCount) {
        table.rows.load("items");
        await context.sync();
        table.rows.deleteRows(table.rows.items.slice(nRows));
      }
      if (nCols !== table.columnCount) {
        const width = shape.width;
        if (nCols > table.columnCount) {
          table.columns.add(null, nCols - table.columnCount);
        } else {
          table.columns.load("items");
          await context.sync();
          table.columns.deleteColumns(table.columns.items.slice(nCols));
        }
        table.columns.load("items");
        await context.sync();
        for (const column of table.columns.items) {
          column.width = width / nCols;
        }
      }
      await context.sync();
      for (let r = 0; r < nRows; r++) {
        for (let c = 0; c < nCols; c++) {
          table.getCellOrNullObject(r, c).text = rows[r][c];
        }
      }
      await context.sync();
      return true;
    });
  }

  async getProject(): Promise<LinkProject | null> {
    const named = await PowerPoint.run(async (context) => {
      const prop =
        context.presentation.properties.customProperties.getItemOrNullObject(
          PROJECT_PROPERTY,
        );
      prop.load("value");
      await context.sync();
      return prop.isNullObject ? null : String(prop.value);
    });
    const recorded = parseProjectUri(named);
    if (recorded !== null) {
      return recorded;
    }
    // Where the add-in kept it before it was a document property, on the
    // hub serving it
    const saved = Office.context.document.settings.get(SETTINGS_PROJECT);
    if (
      saved &&
      typeof saved.owner === "string" &&
      typeof saved.name === "string"
    ) {
      return { hub: "", owner: saved.owner, name: saved.name };
    }
    return null;
  }

  async setProject(project: LinkProject | null): Promise<void> {
    await PowerPoint.run(async (context) => {
      const props = context.presentation.properties.customProperties;
      const prop = props.getItemOrNullObject(PROJECT_PROPERTY);
      await context.sync();
      if (!prop.isNullObject) {
        prop.delete();
      }
      if (project !== null) {
        props.add(PROJECT_PROPERTY, getProjectUri(project));
      }
      await context.sync();
    });
    const settings = Office.context.document.settings;
    if (settings.get(SETTINGS_PROJECT) === null) {
      return;
    }
    settings.remove(SETTINGS_PROJECT);
    await new Promise<void>((resolve, reject) =>
      settings.saveAsync((result) =>
        result.status === Office.AsyncResultStatus.Succeeded
          ? resolve()
          : reject(new Error(result.error.message)),
      ),
    );
  }

  getDocumentUrl(): string | null {
    return Office.context.document.url || null;
  }

  getContent(): Promise<string> {
    return new Promise((resolve, reject) => {
      Office.context.document.getFileAsync(
        Office.FileType.Compressed,
        { sliceSize: 4 * 1024 * 1024 },
        (result) => {
          if (result.status !== Office.AsyncResultStatus.Succeeded) {
            reject(new Error(result.error.message));
            return;
          }
          readFile(result.value).then(
            (bytes) => resolve(encodeBase64(bytes)),
            reject,
          );
        },
      );
    });
  }

  async linkShape(
    ref: ShapeRef,
    tag: string,
    inline?: { text: string; start: number },
  ): Promise<void> {
    await PowerPoint.run(async (context) => {
      const shape = await findShape(context, ref);
      if (!inline) {
        await setLink(context, shape, tag);
        await context.sync();
        return;
      }
      const values = (await readShapeValues(context, shape)).filter(
        (v) => v.start !== inline.start,
      );
      values.push({ tag, ...inline });
      writeShapeValues(
        shape,
        values.sort((a, b) => a.start - b.start),
      );
      await context.sync();
    });
  }

  async getSelectedLinks(): Promise<LinkedShape[]> {
    return PowerPoint.run(async (context) => {
      const slides = context.presentation.slides;
      slides.load("items/id");
      const selectedSlides = context.presentation.getSelectedSlides();
      selectedSlides.load("items/id");
      const shapes = context.presentation.getSelectedShapes().load(SHAPE_PROPS);
      const range = context.presentation.getSelectedTextRangeOrNullObject();
      range.load("start");
      await context.sync();
      const slideId = selectedSlides.items[0]?.id ?? "";
      const slideNumber = slides.items.findIndex((s) => s.id === slideId) + 1;
      const linked: LinkedShape[] = [];
      const links = shapes.items.map((shape) =>
        shape.tags.getItemOrNullObject(COMPONENT_TAG).load("value"),
      );
      const recorded = shapes.items.map((shape) =>
        shape.tags.getItemOrNullObject(SOURCES_TAG).load("value"),
      );
      await context.sync();
      for (const [i, shape] of shapes.items.entries()) {
        const tag = readShapeTag(shape, links[i]);
        const sources = readShapeSources(recorded[i]);
        if (tag === null) {
          if (!TEXT_SHAPE_TYPES.includes(shape.type)) {
            continue;
          }
          // Its values in sentences, only the one at the cursor if there's one
          const text = shape.textFrame.textRange;
          text.load("text");
          const values = await readShapeValues(context, shape);
          values.forEach((value, index) => {
            const at = locateInlineValue(text.text, value);
            if (
              at < 0 ||
              (!range.isNullObject &&
                (range.start < at || range.start > at + value.text.length))
            ) {
              return;
            }
            try {
              linked.push({
                id: shape.id,
                slideId,
                slideNumber,
                name: shape.name,
                tag: value.tag,
                component: getComponent(value.tag),
                inline: { index, text: value.text, start: at },
                source: sources[getSourceKey(value.tag)] ?? null,
              });
            } catch {
              // A bad link shows when updating, with why
            }
          });
          continue;
        }
        try {
          linked.push({
            id: shape.id,
            slideId,
            slideNumber,
            name: shape.name,
            tag,
            component: getComponent(tag),
            isTable: shape.type === "Table",
            source: sources[getSourceKey(tag)] ?? null,
          });
        } catch {
          // A bad link shows when updating, with why
        }
      }
      return linked;
    });
  }

  onSelectionChanged(handler: () => void): void {
    Office.context.document.addHandlerAsync(
      Office.EventType.DocumentSelectionChanged,
      () => handler(),
    );
  }
}
