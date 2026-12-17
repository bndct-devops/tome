# v3.5.1

Two fixes: importing a StoryGraph or Goodreads export that lists a book twice, and the volumes a series wish counts.

## Fixed

**Importing a StoryGraph or Goodreads export no longer fails when the export
lists a book twice.** StoryGraph keeps one row per edition, so a book logged
as hardcover and again as ebook is two rows in the export and one book in
Tome. Applying such an import ended in a server error and nothing was
written. The preview now shows one line per book and says how many entries
of the export it stands for. Also fixed in the same import: a Kindle
edition's Amazon ID is no longer read as an ISBN, a row for a volume the
library does not have is no longer filed on another volume of the same
series, and an ISBN-10 in the export matches a book stored with its
ISBN-13. Thanks to @arcanaemia for the report. (#365)

**A wish for a whole series only counts the volumes you can see.** Its
volume list and the "a volume is available" notice now follow the same
library visibility rule as the rest of Tome. Thanks to @HLMLSAMDO for the
report. (#367)

## Upgrade

```
docker pull ghcr.io/bndct-devops/tome:latest && docker compose up -d
```

No database or configuration changes.

---

**Full Changelog**: https://github.com/bndct-devops/tome/compare/v3.5.0...v3.5.1
