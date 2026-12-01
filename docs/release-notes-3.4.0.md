# v3.4.0 "Yearbook"

A yearbook is the book a year leaves behind. This release has one thing in it: yours.

First, thank you. To everyone using Tome, sending pull requests, translating it, telling me what they want or just telling me what broke.

A lot landed in 2026: a whole new look, performance improvements, a reading calendar, a page for all your highlights, an iOS app (still in TestFlight), Xteink support, and three languages I do not speak, done by people who do. And then I wanted a Wrapped for my reading, so I built one.

## Highlights

**Yearbook.** Your reading year as a story you page through, built from what your server recorded. Hours, books finished, the series you lived in and the ones you binged, your latest night, how fast you read, your fastest and longest book, the days you read, your favourites and the books you gave one star. A page with too little to say is left out, so a light year gets a shorter story and never a false line. Mine says 378 hours, not a single day missed, and one night that ended at 05:48.

![Yearbook, the first page](https://raw.githubusercontent.com/bndct-devops/tome/main/docs/screenshots/yearbook.jpg)

**Save it or share it.** Every page saves as an image, wide or tall, or all pages as a zip. You can also create a public link: it is served by your own server, shows a frozen copy of your year, can expire, and gets a preview card in chat apps.

**Keep a series private.** Any series can be kept private. It still counts in your totals and is never named or shown, not in a saved image and not in a link.

**Open for two months.** Yearbook is open from 1 December to 31 January. You find it on Home, in the bell, next to the title on the Stats page, and at the top of the What's new panel after this update. Nothing counts how often it is opened, saved or shared.

Show yours, or see what others read: https://github.com/bndct-devops/tome/discussions/350

How it counts and everything else: https://tome.bndct.sh/docs/yearbook/

## Also

- The What's new panel can lead with a call-out for a new feature. The Yearbook is the first.
- French is fully translated again, the Yearbook included, with a glossary of recurring terms. (#349, #352)
- Stats on a phone: the range buttons no longer wrap inside themselves in French and Spanish, and the row scrolls sideways like the Stats tabs.

## Thanks

To @llaumgui, who translated every remaining French string and then the whole Yearbook overnight, in time for this release.

## Upgrade

```
docker pull ghcr.io/bndct-devops/tome:latest && docker compose up -d
```

Nothing has to be configured. On first start Tome adds five columns to the table of share links; existing links are untouched. To keep the Yearbook open all year, set `TOME_YEARBOOK_ALWAYS=true`. If your server sits behind a reverse proxy, set `TOME_PUBLIC_URL` so shared links carry the right address.

The Yearbook is in English and French. Spanish and Chinese follow when the translations are in.

KOReader: no new plugin build. TomeSync stays at build 55.

---

Every change in detail: https://tome.bndct.sh/docs/changelog
