// Preprint in the style of arXiv papers, from the arkheion template on
// Typst Universe: https://typst.app/universe/package/arkheion
#import "@preview/arkheion:0.1.3": arkheion
#import "calkit.typ": *

#show: arkheion.with(
  title: "Paper title",
  authors: (
    (
      name: "Author Name",
      email: "author@example.com",
      affiliation: "Organization",
    ),
  ),
  abstract: [Summarize the paper here.],
  keywords: ("First keyword", "Second keyword"),
  date: datetime.today().display(),
)

= Introduction

Start writing here.
