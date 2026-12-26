// IEEE paper, from the charged-ieee template on Typst Universe:
// https://typst.app/universe/package/charged-ieee
#import "@preview/charged-ieee:0.1.4": ieee
#import "calkit.typ": *

#show: ieee.with(
  title: "Paper title",
  authors: (
    (
      name: "Author Name",
      department: [Department],
      organization: [Organization],
      location: [City, Country],
      email: "author@example.com",
    ),
  ),
  abstract: [Summarize the paper here.],
  index-terms: ("First term", "Second term"),
  bibliography: none,
)

= Introduction

Start writing here.
