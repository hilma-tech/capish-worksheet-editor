# Capish Worksheet Editor

Static one-page editor for Capish worksheet `.preview.html` files stored in
the "Capish Generated Content" Google Shared Drive. Opened from the
worksheet's "Edit in a browser" button, it signs the teacher in with their
@hilma.tech account, loads the worksheet from Drive, renders it in an iframe
(the worksheet file carries its own renderer/editor), and PATCHes every
debounced edit back to the same Drive file. No backend, no data stored here —
this page is only glue.

Two URL forms:

- `/?fileId=<driveFileId>` — open a known Drive file (legacy links).
- `/?name=<file name>#data=<gzip+base64url worksheet JSON>` — the normal
  form. The editor resolves the name inside the shared folder itself; if the
  file does not exist yet, it CREATES it from the JSON in the fragment
  (using `template.html`) and registers the row in the shared `_INDEX` doc —
  the teacher's click is the save, so a chat session whose Drive save failed
  still hands off correctly. When the named file exists, Drive wins and the
  fragment is ignored.

`template.html` is GENERATED — do not edit by hand. It is produced by
`capish-generator-skill/scripts/make_editor_template.py` from the skill's
`render_preview.py` and must be regenerated here whenever the renderer
changes, so editor-created files stay byte-identical to renderer output.

Setup (one-time, admin): create an internal OAuth Web client in Google Cloud
console with this site's origin as an authorized JavaScript origin, and put
the client ID into `CLIENT_ID` in index.html.
