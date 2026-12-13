"""Make ``components.pptx``, a deck whose shapes are linked to a project's
figures, values, and tables, for the tests.

Run with ``uv run --with python-pptx test/make-components-pptx.py``.
"""

import io
import os

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt


def link(shape, tag: str, where: str = "title") -> None:
    shape._element.xpath("./*/p:cNvPr")[0].set(where, tag)


pres = Presentation()
blank = pres.slide_layouts[6]
# A figure, a value in the alt text PowerPoint shows, and an unlinked shape
slide = pres.slides.add_slide(blank)
buf = io.BytesIO()
Image.new("RGB", (400, 400), "gray").save(buf, format="PNG")
pic = slide.shapes.add_picture(buf, Inches(1), Inches(1), width=Inches(4))
link(pic, "calkit:figures/plot.png?kind=figure")
box = slide.shapes.add_textbox(Inches(6), Inches(1), Inches(3), Inches(1))
run = box.text_frame.paragraphs[0].add_run()
run.text = "0.00"
run.font.bold = True
run.font.size = Pt(40)
run.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)
link(box, "calkit:results/stats.json?kind=value&key=gain&format=%2B.2f")
note = slide.shapes.add_textbox(Inches(6), Inches(3), Inches(3), Inches(1))
note.text_frame.text = "Not linked"
link(note, "A note about the figure", where="descr")
# A value typed in a sentence, split into runs as PowerPoint can
inline = slide.shapes.add_textbox(Inches(1), Inches(6), Inches(8), Inches(1))
para = inline.text_frame.paragraphs[0]
para.add_run().text = "Gain: {{calkit:results/st"
tail = para.add_run()
tail.text = "ats.json?kind=value&key=gain&format=%2B.2f}}% of energy"
tail.font.italic = True
# A table
slide = pres.slides.add_slide(blank)
table = slide.shapes.add_table(
    2, 2, Inches(1), Inches(1), Inches(6), Inches(1)
)
for r, row in enumerate([["Case", "Gain"], ["old", "1"]]):
    for c, text in enumerate(row):
        table.table.cell(r, c).text = text
link(table, "calkit:results/cases.csv?kind=table")
pres.save(os.path.join(os.path.dirname(__file__), "components.pptx"))
