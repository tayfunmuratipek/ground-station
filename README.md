# Ground Station — Public Dashboard

A static GitHub Pages dashboard for the multi-satellite SDR ground station.

The site reads public JSON files from `data/public/` and displays station status,
recent reception events, decoded messages, signal statistics, and archive links.
It does not contain receiver/decoder code; that runs separately on the Raspberry Pi.

## Publish on GitHub Pages

1. Create/use the repository `ground-station`.
2. Extract this ZIP into the repository root (keep the directory structure).
3. Commit and push to the default branch.
4. In GitHub, open **Settings → Pages**.
5. Under **Build and deployment**, choose **GitHub Actions**.
6. The included workflow deploys the static site on every push to `main` or `master`.

The dashboard will be available at `https://YOUR-USERNAME.github.io/ground-station/`.

## JSON data contract

The dashboard fetches:

- `data/public/station.json` — station identity and current status
- `data/public/latest.json` — latest messages and reception events
- `data/public/messages/YYYY-MM-DD.json` — daily archive (linked from the page)

Keep these JSON files valid UTF-8. Timestamps must be ISO 8601 UTC, preferably ending in `Z`.
Unknown satellite/protocol values should be `null` or `"Unknown"` rather than guessed.

### Updating data

The Raspberry Pi can periodically commit updated JSON files to this repository
(or to a separate data branch, with a later workflow to publish them). Never put
GitHub tokens in browser JavaScript or public JSON. Do not publish raw IQ captures
or private/unauthorized communications.

## Local preview

From the repository root, run a simple static server:

```bash
python3 -m http.server 8000
```

Then open `http://localhost:8000/`. Opening `index.html` directly as a `file://` URL
may prevent JSON fetch requests from working.

## Project scope

This is a multi-satellite, extensible dashboard. It is not limited to İTÜpSAT1 or
Connecta. Reception capability depends on antenna, SDR bandwidth, satellite
visibility, transmission status, and supported decoders.


## Message archive and details (v0.2.0)

- The dashboard shows the 10 newest messages in a two-column card layout.
- **View all messages** opens `archive.html`, which combines the latest feed with daily archive JSON files listed in `data/public/messages/index.json`.
- Selecting a message opens `message.html?id=<message-id>` with satellite identity and position, RF reception parameters, raw HEX/ASCII payload, decoded text/telemetry, CRC, and receiver/decoder metadata.
- Fields not supplied by a receiver/decoder are displayed as “Not available”; orbital coordinates must be supplied by a future station pipeline and are not inferred by the website.
- Sample message data are DEMO ONLY and must not be interpreted as real satellite observations.
