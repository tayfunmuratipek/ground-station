# Public data

`station.json` and `latest.json` are consumed by the GitHub Pages dashboard.
Archive pages hold at most 50 records and live under
`messages/YYYY-MM-DD/page-NNN-<sha256>.json`. The archive index lists
their paths and counts in newest-first order. The browser requests one page
initially and loads more on demand. Completed pages retain their URLs when
new records are appended to the same UTC day.

These are demo records. Replace them with real receiver output when the Pi
pipeline is ready. Do not publish raw IQ files, credentials, private traffic,
or unverified claims about satellite identity.

## Stage selected messages and media

Run the exporter from the repository root with the installed Python environment.

```bash
.venv/bin/python -m app.public_export \
  --db /var/lib/ground-station/database/groundstation.db \
  --output /tmp/ground-station-public-preview \
  --message-id 42 --media-manifest /path/to/reviewed/media.json
```

The example message ID is a placeholder. Each selected ID must refer to a decoded
record. The exporter opens SQLite read-only and writes a new staging directory.
It includes text and hex only with `--include-payload` after review.

The optional media manifest maps selected database IDs to reviewed files beside
or below the manifest. For example, `{"42":[{"path":"beacon.png","label":"Decoded image"}]}`.
Only include files approved for public release. The snapshot uses content hashes
for public filenames and omits original paths and decoder metadata.

The message page displays PNG, JPEG, WebP and GIF, plays WAV, MP3, Ogg, FLAC,
M4A, MP4 and WebM when supported by the browser, and provides downloads for
TXT, CSV, JSON, TIFF and binary attachments. The input files must already be
decoded or converted into one of these formats.

Review the staged output before copying it into `web/data/public/`. Keep the
existing public `station.json` alongside the feed. Keep the approved message
archive, media files and index together in the Pages deployment.

## Multimedia demo

The checked-in feed contains 18 simulated receptions covering every supported
file extension. DEMO-SAT identities, imagery, receiver waterfalls, tones and
telemetry are illustrative. No live received signal or real satellite identity
is claimed by these sample records.

SQLite stores message details and structured attachment descriptors such as
format, MIME type and size. Approved media bytes are separate files. The Pages
export places them under `data/public/media/` using content-hashed filenames
and connects them to messages through `media[].path`. Media files are read
and copied in chunks during export.
