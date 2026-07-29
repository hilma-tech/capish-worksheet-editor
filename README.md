# Capish Worksheet Editor

Static one-page editor for Capish worksheet `.preview.html` files stored in
the "Capish Generated Content" Google Shared Drive. Opened as
`/?fileId=<driveFileId>` (linked from the worksheet's "Edit in a browser"
button), it signs the teacher in with their @hilma.tech account, loads the
worksheet from Drive, renders it in an iframe (the worksheet file carries its
own renderer/editor), and PATCHes every debounced edit back to the same Drive
file. No backend, no data stored here — this page is only glue.

Setup (one-time, admin): create an internal OAuth Web client in Google Cloud
console with this site's origin as an authorized JavaScript origin, and put
the client ID into `CLIENT_ID` in index.html.
