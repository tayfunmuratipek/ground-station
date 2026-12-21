# Science First — deployment and validation

## Pi configuration

The station uses the existing science_first scheduler and config/science_catalog.json.
METEOR remains priority 100. To boost a confirmed SSTV window to 99, place a JSON array
in /etc/ground-station/sstv-events.json. Each entry needs numeric norad_id and
frequency_hz, and ISO 8601 start and end with UTC offsets. Only overlapping SSTV
candidates within 5 kHz qualify. No event is enabled by default.

## Image reception

The 2 MS/s signed IQ recovery path accepts 137.1 and 137.9 MHz when the digital
oscillator can represent the offset exactly. Direct, unshifted, tracked and filtered
trials share a 720 second budget. The tracked trial integrates predicted offsets with
continuous phase. Only complementary VCID 5 frames survive the merge. Inspect
tracked_added, vcid5_gaps and full_rows_N. Gaps refer to the first to last observed
counter. No pixels are invented. The normal channel decoder remains available.
SatDump builds MSU-MR channels and composites from matching bands. Bounds require
a geographic pixel-area WGS84 GeoTIFF. A strip alone has no assumed footprint.

The Pi SSTV library selects modes from the header. The spatial noise test is a heuristic.
SSDV checks CRC and image dimensions. Files under /var/lib/ground-station/ssdv have
a 24 hour reuse window. Repeated passes require matching spacecraft, format, transmitter,
image ID, geometry and a common identical packet. Unknown final packet means unknown
percentage. No speculative joins of disjoint packet ranges.

## Content and storage

The existing audio_review_enabled flag stays false. FM and sideband activity tests
only screen review files. They cannot verify speakers or consent. Codec2 is installed
on the Pi but requires a documented frame layout and mode before decoding. Public
decoder-produced WAVs use the media player. Directed APRS and mailbox text stay local.
Only approved broadcasts appear in highlights. Fitter text is parsed from the
gr-satellites FUNcube FM payload. See [FUNcube Fitter messages](https://funcube.org.uk/ground-segment/fitter-messages/).

Initialization installs science_catalog, observation_index and scientific_events,
plus scientific_measurements, image_products, audio_products and meaningful_messages
views. Original receptions and published pages are preserved. No new science is inferred
from historical frames. Quarantined frames cannot count as successful observations.
Content quality and science value are routing weights, not physical confidence.
The first 32 eligible readings appear in the public summary. Full evidence remains local.
A computed position requires verified measurement time. The chart explicitly labels
fallback reception times. No cosmic event is inferred from individual counts.

## Metrics and validation

The dashboard uses public pass items for rolling 1, 7 and 30 day counts. Hidden products
are excluded. Content ratio is highlighted items divided by visible items. Image totals
use unique paths. Science success uses live-journal observations, one terminal
session per protected target with at least one indexed image or reading, divided by
terminal target sessions. It can include partial images. Retained history may be shorter
than the selected period. Stale or missing journal results show a dash.

On a copy of the Pi database, two initialization runs passed quick_check. The historical
index contained 31 image records, one meaningful broadcast, 515 parsed payloads and
107 frames. The 24 hour check returned 1 of 26 sessions and the seven-day check 4 of 59.
No pending records were added by migration. These are sample counts, not forecasts.

Run python -m unittest discover -s tests -t . in an isolated checkout with the Pi
dependencies. Run node scripts/check_science.cjs with Playwright and optional BROWSER
executable or SITE base URL ending in a slash. Verify python -m app.validate_public_archive
web/data/public before pushing. Stop and restart only outside protected observations.
Back up the active configuration and SQLite with the SQLite backup API. The previous
code at 727e999 can ignore the added tables. Keep the current database on rollback
so newer reception data survives. Check both systemd services and live-journal timestamps.
