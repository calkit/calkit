// Slides, a page for each top-level heading, without any package
#import "calkit.typ": *

#let info = (
  title: "Presentation title",
  author: "Author Name",
)

#set document(title: info.title)
#set page(paper: "presentation-16-9", margin: 2cm)
#set text(size: 22pt)
#show heading.where(level: 1): it => {
  pagebreak(weak: true)
  block(below: 1em, text(size: 30pt, it.body))
}

#align(center + horizon)[
  #text(size: 40pt, weight: "bold", info.title)

  #info.author
]

= First slide

- Start writing here.
