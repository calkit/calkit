/**
 * PowerPoint's side of the add-in: finding the shapes a deck links to a
 * project, and putting figures, values, and tables in slides, through
 * Office.js.
 *
 * Links are written as the first line of a shape's alt text description,
 * which PowerPoint shows in its Alt Text pane and LibreOffice keeps, unlike
 * the title. A title that's a tag, e.g., from Google Slides, is read too.
 */
import type { Picture } from "../core/figures";
import type { BadLink, LinkedShape, PresentationHost } from "../core/host";
import { getComponent, readTag, setTagInDescription } from "../core/tags";

// Alt text, which links are kept in, came in 1.10, as did resizing tables
// in 1.9, so one check covers everything
export const REQUIRED_API = "1.10";
const SETTINGS_PROJECT = "calkit.project";
// The document property naming the deck's project, as 'owner/name', which
// shows in PowerPoint's properties and is read by the CLI too
const PROJECT_PROPERTY = "Calkit project";
const SHAPE_PROPS =
  "items/id,items/name,items/type,items/altTextTitle,items/altTextDescription";
// The picture's content hash, so an update can skip one already current
const FIGURE_HASH_TAG = "CALKIT_FIGURE_SHA256";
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

async function setLink(
  context: PowerPoint.RequestContext,
  shape: PowerPoint.Shape,
  tag: string,
): Promise<void> {
  shape.load("altTextDescription");
  await context.sync();
  shape.altTextDescription = setTagInDescription(shape.altTextDescription, tag);
}

export class PowerPointHost implements PresentationHost {
  getMissingSupport(): string | null {
    if (
      !Office.context.requirements.isSetSupported("PowerPointApi", REQUIRED_API)
    ) {
      return "Update PowerPoint to use Calkit; it needs PowerPoint 2024, Microsoft 365, or PowerPoint on the web";
    }
    return null;
  }

  async findLinkedShapes(): Promise<{ linked: LinkedShape[]; bad: BadLink[] }> {
    return PowerPoint.run(async (context) => {
      const slides = context.presentation.slides;
      slides.load("items/id");
      await context.sync();
      const linked: LinkedShape[] = [];
      const bad: BadLink[] = [];
      const props = SHAPE_PROPS;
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
            const tag = readTag(shape.altTextTitle, shape.altTextDescription);
            if (tag === null) {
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
            const fits = {
              figure: shape.type === "Image",
              value: [
                "TextBox",
                "GeometricShape",
                "Placeholder",
                "Callout",
              ].includes(shape.type),
              table: shape.type === "Table",
            }[component.kind];
            if (!fits) {
              const kind = {
                figure: "a picture",
                value: "a text box or shape with text",
                table: "a table",
              }[component.kind];
              bad.push({
                ...found,
                error: `shows ${component.path}, so it should be ${kind}`,
              });
              continue;
            }
            linked.push({ id: shape.id, slideId, ...found, tag, component });
          }
        }
        level = next;
      }
      return { linked, bad };
    });
  }

  async insertFigure(tag: string, picture: Picture): Promise<void> {
    const slideId = await PowerPoint.run(getSelectedSlideId);
    const id = await addPicture(slideId, picture, NEW_LEFT, NEW_TOP, NEW_WIDTH);
    await PowerPoint.run(async (context) => {
      const shape = context.presentation.slides
        .getItem(slideId)
        .shapes.getItem(id);
      await setLink(context, shape, tag);
      shape.tags.add(FIGURE_HASH_TAG, await getHash(picture.base64));
      await context.sync();
    });
  }

  async insertValue(tag: string, text: string): Promise<void> {
    await PowerPoint.run(async (context) => {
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
      await context.sync();
    });
  }

  async insertMarker(marker: string): Promise<void> {
    await PowerPoint.run(async (context) => {
      const range = context.presentation.getSelectedTextRangeOrNullObject();
      await context.sync();
      if (range.isNullObject) {
        throw new Error("Select where in a text box the value goes");
      }
    });
    await insertText(marker);
  }

  async insertTable(tag: string, rows: string[][]): Promise<void> {
    await PowerPoint.run(async (context) => {
      const slideId = await getSelectedSlideId(context);
      const shape = context.presentation.slides
        .getItem(slideId)
        .shapes.addTable(rows.length, rows[0].length, {
          values: rows,
          left: NEW_LEFT,
          top: NEW_TOP,
          width: NEW_WIDTH * 1.5,
        });
      await setLink(context, shape, tag);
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
      shape.name = old.name;
      shape.altTextDescription = setTagInDescription(
        old.description,
        linked.tag,
      );
      if (old.title && old.title !== linked.tag) {
        shape.altTextTitle = old.title;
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

  async getProject(): Promise<{ owner: string; name: string } | null> {
    const named = await PowerPoint.run(async (context) => {
      const prop =
        context.presentation.properties.customProperties.getItemOrNullObject(
          PROJECT_PROPERTY,
        );
      prop.load("value");
      await context.sync();
      return prop.isNullObject ? null : String(prop.value);
    });
    const parts = (named ?? "").split("/");
    if (parts.length === 2 && parts[0] && parts[1]) {
      return { owner: parts[0], name: parts[1] };
    }
    // Where the add-in kept it before it was a document property
    const saved = Office.context.document.settings.get(SETTINGS_PROJECT);
    if (
      saved &&
      typeof saved.owner === "string" &&
      typeof saved.name === "string"
    ) {
      return { owner: saved.owner, name: saved.name };
    }
    return null;
  }

  async setProject(
    project: { owner: string; name: string } | null,
  ): Promise<void> {
    await PowerPoint.run(async (context) => {
      const props = context.presentation.properties.customProperties;
      const prop = props.getItemOrNullObject(PROJECT_PROPERTY);
      await context.sync();
      if (!prop.isNullObject) {
        prop.delete();
      }
      if (project !== null) {
        props.add(PROJECT_PROPERTY, `${project.owner}/${project.name}`);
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

  async getSelectedLinks(): Promise<LinkedShape[]> {
    return PowerPoint.run(async (context) => {
      const slides = context.presentation.slides;
      slides.load("items/id");
      const selectedSlides = context.presentation.getSelectedSlides();
      selectedSlides.load("items/id");
      const shapes = context.presentation.getSelectedShapes().load(SHAPE_PROPS);
      await context.sync();
      const slideId = selectedSlides.items[0]?.id ?? "";
      const slideNumber = slides.items.findIndex((s) => s.id === slideId) + 1;
      const linked: LinkedShape[] = [];
      for (const shape of shapes.items) {
        const tag = readTag(shape.altTextTitle, shape.altTextDescription);
        if (tag === null) {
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
