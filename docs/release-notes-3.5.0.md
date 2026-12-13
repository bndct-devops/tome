# v3.5.0 "Bookplate"

A bookplate is the label inside a cover that says whose library the book belongs to. The main thing in this release is a Calibre import.

## Highlights

**Calibre import.** There is a new tab under Admin. Point it at a Calibre library and it first tells you what is in there: which books Tome can take, which need converting first (AZW3, KEPUB and so on) and which files are missing, damaged or copy-protected. Then it imports the readable ones with Calibre's metadata and covers. You can copy them into Tome's library or leave the files where they are ("Use in place"). Running it again takes only what is new. Tome only reads the Calibre folder, so a read-only mount works. Not in yet: conversion, custom columns and ratings. Guide: https://tome.bndct.sh/docs/calibre/

![The Calibre import tab after a check](https://raw.githubusercontent.com/bndct-devops/tome/main/docs/screenshots/calibre-import.png)

**SSO only.** `TOME_OIDC_ONLY=true` turns password sign-in off in the web, the apps and OPDS. OPDS apps use a PIN and the Tome app uses Quick Connect. A new server has no setup page then, the first account comes from SSO. `TOME_OIDC_AUTO_CONNECT=true` skips the sign-in page and goes straight to your identity provider. Both do nothing while SSO is not fully configured. Link your admin account to SSO in Settings before you turn passwords off. (#357)

**Two KOReader highlight bugs.** A highlight without a note that arrived from another device could crash the Bookmarks list in KOReader. That is fixed on the server, so it also works with a plugin that has not updated. The worse one: if KOReader crashed or lost power right after such a highlight arrived, the next sync deleted it from Tome and from every other device. That needs the new plugin build. Highlights already lost this way do not come back. (#360)

## Also

- CrossInk 2.0.0 sends its reading stats again. The released firmware uses different addresses than the release candidate, so "Sync Book" showed "Server error (HTTP 404)". The reader kept what it could not send, the missing days arrive with the next sync. (#355)
- If the identity provider is down, "Sign in with SSO" goes back to the sign-in page with a message and no longer shows a server error.

## Security

- `react-router` 7.18.7, `cross-spawn` 7.1.2, `minimatch` 11.0.13 and `terser` 5.51.4, for seven advisories. None can be reached in a running Tome: the `react-router` ones are in modes Tome does not use, the other three packages only run while the frontend is built.

## Thanks

To @omer-biz for the Bookmarks fix and for reporting the deleted highlights afterwards, to @llaumgui for the SSO request and to @akrreh for the CrossInk report.

## Upgrade

```
docker pull ghcr.io/bndct-devops/tome:latest && docker compose up -d
```

Nothing to configure. On first start Tome adds one table and one column for the Calibre import. To use the import, mount your Calibre folder into the container at `/calibre` (read-only is fine) or set `TOME_CALIBRE_DIR`.

KOReader: the highlight fix needs TomeSync build 57 (1.20.3) - your plugin self-updates (Settings > Check for updates, or enable auto-check on launch). Older builds keep working.

---

Every change in detail: https://tome.bndct.sh/docs/changelog
