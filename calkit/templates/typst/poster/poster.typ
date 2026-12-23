// A0 poster in two columns, without any package
#import "calkit.typ": *

#let info = (
  title: "Poster title",
  authors: "Author Name, Institution",
)

#set document(title: info.title)
#set page(paper: "a0", margin: 3cm)
#set text(size: 32pt)
#show heading: set text(size: 48pt)

#align(center)[
  #text(size: 96pt, weight: "bold", info.title)

  #text(size: 48pt, info.authors)
]

#v(2cm)

#columns(2, gutter: 3cm)[
  = Introduction

  Start writing here.

  = Methods

  How it was done.

  #colbreak()

  = Results

  What was found.

  = Conclusions

  What it means.
]
