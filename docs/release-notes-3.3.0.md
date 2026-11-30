# v3.3.0 "Flipbook"

A flipbook is a small book whose pages make a moving picture when you flip through them. This release makes Tome move: covers travel between pages, and the whole app feels faster and smoother. The rest is bug fixes, most of them reported in the last week.

## Highlights

**Covers travel between pages.** Click a book or a series and the cover you clicked grows into the cover of the page it opens. Back sends it home again. This needs a browser with view transitions; in others the page opens as before.

**One kind of motion everywhere.** Pages, sections and themes change with a short cross-fade. Sorting, grouping, or switching the library between grid and list sends each cover to its new place. Menus, dialogs, tabs and list rows move the same way on every page. If your system asks for reduced motion, all of it stays still.

**Faster and smoother.** There are no benchmark numbers here, it just feels quicker. A book's page shows its cover and title at once when opened from a list, and stepping to the next volume no longer reloads the page. On Stats and the calendar, changing the range moves the bars and figures to their new values instead of starting the page over. Long lists stay quick: a library scrolled far down, the Admin metadata table, a Hardcover page with hundreds of books.

## Also

- Downloads keep the file's own cover. An EPUB no longer loses its full-size cover and a comic no longer gets its first page twice, reported by @jayhemnani9910. (#344)
- Libraries and shelves can be reordered in the sidebar by dragging.
- Bulk edit can change books between volume and chapter. (#338)
- Bindery: a series entry can be accepted as volumes or chapters, or rejected whole. (#338)
- Bindery: accepting a second series while one is importing no longer breaks the first. The second one waits in line. (#338)
- A file named like "Series Vol 1 Ch 1-7.cbz" comes in as volume 1, not as chapter 1 of "Series Vol 1".
- A book opened from "No series" has a step back to that list above its title. (#338)
- A downloaded EPUB with an ISBN keeps its unique identifier and stays valid, contributed by @jayhemnani9910. (#334)
- ISBNs are read from calibre and retail EPUBs, contributed by @jayhemnani9910. (#335)
- KOReader highlights on a book without a file show on the Highlights page and in "On this day". (#331)
- Back on a Settings or Admin page leaves the page instead of stepping through every section you visited.
- A cover that is still loading holds its place in its own colour instead of a grey shimmer.

## Thanks

To @theoretischer for the Bindery and chapter reports in #338, and to @jayhemnani9910 for two pull requests and the download cover report.

## Upgrade

```
docker pull ghcr.io/bndct-devops/tome:latest && docker compose up -d
```

Nothing has to be configured. On first start Tome adds one column, and then works out the colours of your existing covers in the background.

KOReader: no new plugin build. TomeSync stays at build 55.

---

Every change in detail: https://tome.bndct.sh/docs/changelog
