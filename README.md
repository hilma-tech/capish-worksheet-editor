# capish-worksheet-editor — retired

**This repository is retired. The worksheet editor lives in
[`hilma-tech/capish-publisher`](https://github.com/hilma-tech/capish-publisher),
at `capish-publisher/src/ws/`, and is served by the publisher itself at
`/api/agents/publisher/editor`.**

> That repo is being renamed to **`hilma-tech/capish-content`** — it now holds the
> publisher, the generator skill and the content knowledge base together. GitHub
> redirects the old name, so the link above keeps working either way.

## What happened

This repo held a standalone editor page on GitHub Pages: it signed the teacher in
with their @hilma.tech account, loaded a worksheet's `.preview.html` from the
shared Drive, and PATCHed edits back. That design belonged to the era when a
worksheet *was* a single HTML file in Drive.

Under the v0.15 refactor a worksheet became two files — a Google Doc holding the
passage (the native Capish import path) and a JSON sidecar holding everything
else — served by the publisher over the worksheet CRUD contract. The editor moved
to the publisher on 2026-08-10 and gained side-by-side Doc rendering, live
updates from Drive's change feed, draft caching and publish-from-the-editor.
This copy stopped receiving changes at that point.

## What is left here

`index.html` is a static notice page telling anyone with an old bookmark where
the editor went. It is deliberately not a redirect: old links identify a
worksheet by its Drive file name, and the new editor identifies it by worksheet
id, so there is nothing to forward them to.

`template.html` — the generated renderer template that kept editor-created files
byte-identical to the skill's output — was deleted with the retirement. Its
generator (`make_editor_template.py`) is gone too.

The last working version of the standalone editor is at tag/commit `653f0fc`
(main) and `836ff10` (`refactor/v0.15-server`, never deployed).
