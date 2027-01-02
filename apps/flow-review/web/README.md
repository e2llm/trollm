# Flow review browser

Requires Node.js 22.12 or later (Node 22 recommended). Dependencies are exact
pins. Keep the [shared language menu](../../web-ui/README.md) in the
repository layout. The server serves `dist/` and the same-origin API.

```sh
npm ci
npm run prepare:editor
npm run lint
npm test
npm run build
```

`npm run build` includes TypeScript checking. `npm run check` runs that check
alone. `npm run dev` starts Vite on localhost and proxies `/api` to localhost:8080.
No package data is sent to a third-party renderer or telemetry service.

The [interface catalogues](src/locales/) ship in the hashed browser assets.
The service worker caches them with the editor. Android bundles the same
assets and supplies its locale at startup and on the current message port
when the system language changes. The open draft, sample and pending review
stay in place. If the browser cannot fetch the validator, retry the action
after reconnecting. The editor can load the validator without a reload.

Browser tests exercise the real UI with a mocked inspection API (separate server
checks establish real Rust validation). With an existing Chromium executable:

```sh
PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium npm run test:browser
```

Alternatively install Playwright Chromium explicitly and set
`PLAYWRIGHT_BROWSERS_PATH` consistently for install and tests. Tests start the
Vite server on localhost:4173, or use `FLOW_REVIEW_BROWSER_URL` for an existing
server. They cover the language menu, right-to-left layouts, the
Android message port, the Camp language cookie, import, instructions,
feedback, comparisons and incomplete packages. Run `FLOW_REVIEW_PRODUCTION=1
npm run test:browser` after the build to include offline recovery. Logic tests include a generated 310 KB / 1500-node cycle.

For the maintained test against the actual Rust server, run that server with
the built browser assets and the repository's `flows/starters` mounted as its
package directory, then run:

```sh
FLOW_REVIEW_REAL_API_URL=http://127.0.0.1:8080 \
FLOW_REVIEW_BROWSER_URL=http://127.0.0.1:8080 \
PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium \
npm run test:browser -- --grep 'real API'
```

This test checks mounted source, actual bundle upload, prompts/graph, feedback
download, revision comparison and served dependency notices. It is explicitly
skipped without `FLOW_REVIEW_REAL_API_URL`; fixture browser tests are separate.

The build includes complete upstream license texts from the installed production
lock tree in `dist/third-party-notices.txt`. `scripts/build-notices.mjs` fails if
an installed version differs from the lock or a license text is missing. Keep
this generated asset with the browser distribution; it is linked in the footer.

[Review recovery](../README.md#recover-or-delete-review-notes) uses a separate
IndexedDB database, `trollm-review-notes`. Each record is keyed by mode,
package identity, entry flow and registry. It holds added comments and at
most one unfinished comment, with structured anchors and any edited labels.
The browser reconstructs excerpts from the matching inspection. Inspection
sources and the comparison baseline stay in memory. Export Markdown for
a durable copy. Loading another revision keeps earlier comments in view.

Writes begin immediately. Edits during a transaction queue the latest state.
The transaction compares the stored value with the last successful read or
write. A stale tab can still export its copy. It cannot overwrite a newer
value or undo a deletion. The limits are 128 saved reviews per origin,
256 added comments per review and 128 KiB of UTF-8 JSON per record. The
browser can impose a lower quota. The UI warns about unsaved work and keeps
the export available if a limit is reached. No automatic eviction occurs.

Run `npm test` and the [browser checks](../README.md#development-and-checks)
for persistence, interrupted writes, cross-tab conflicts and deletion.

Use current as baseline, load the next revision, then inspect concrete changes.
Renames appear as removal/addition, and source text changes do not establish
semantic equivalence. Source files are never edited by the browser.

Folder imports strip the browser's common selected root folder; text-file
imports preserve supplied filenames. Root/registry selectors rerun inspection
from the returned source snapshot. Unknown inspection versions are rejected.
Graph and node list initially show 100 matching nodes; expand incrementally.
All nodes remain available, including unassigned and unreachable nodes.
