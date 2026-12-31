# v3.6.0 "Ribbon"

The main things in this release are a bedtime for your reader and a book page on tabs.

## Highlights

**One more chapter.** Set a bedtime on Stats > Habits or in the TomeSync menu. After that time KOReader asks at the end of a chapter: "Good night" or "One more chapter". Good night puts the reader to sleep. The web reader asks too. Stats > Habits counts how often you read on anyway, back through your whole KOReader history. Next to it is a new Deep reading figure: how much of your reading time was in stretches of 20 minutes or more without a break. Nothing asks until you set a bedtime. Guide: https://tome.bndct.sh/docs/one-more-chapter/

![The card in KOReader at the end of a chapter after bedtime](https://raw.githubusercontent.com/bndct-devops/tome/main/docs/screenshots/one-more-chapter-card.png)

**Book page on tabs.** The book page is split into Book, Your reading and Highlights. Your reading shows your time per day, where in the book the time went and the hours of the day you read it most, with sessions and chapters below. On a phone you can swipe between the tabs. A book you have not read looks as before.

![A book page with the Your reading tab open](https://raw.githubusercontent.com/bndct-devops/tome/main/docs/screenshots/book-reading-tab.png)

**Books Tome does not have.** A book you copied to the reader yourself now syncs from the KOReader plugin, as an entry without a file. "Upload this book to Tome" in the TomeSync menu sends the file and makes it a normal library book. If the book is already in your library under another title, the entry's page offers to move your reading there. (#371, #374, #375)

## Also

- Click a book's cover to see it large. Turn it over for your reading of the book, or its description.
- Books from the Bindery and auto-import show up in search without a restart. (#372)
- A failed request while Tome loads no longer signs you out. This happened mostly in Safari.
- "Read twice" on the book page no longer counts a part you simply read over two days.
- Calendar: the outline of a selected day in a corner is no longer cut off.
- KOReader plugin: a file that only exists in someone else's private library no longer blocks sync.

## Security

- Dependency updates for open advisories (Vite, `semver`, `css-what`, `domutils`, `es-toolkit`, `minimatch`, `glob`, `js-yaml`). None can be reached in a running Tome.

## Thanks

To @tapanmeena and @faekiva for the reports.

## Upgrade

```
docker pull ghcr.io/bndct-devops/tome:latest && docker compose up -d
```

Nothing to configure. Tome adds three tables on first start.

KOReader: the bedtime card and the upload need TomeSync build 61 (1.24.0) - your plugin self-updates (Settings > Check for updates, or enable auto-check on launch). Older builds keep working.

---

Every change in detail: https://tome.bndct.sh/docs/changelog
