# SatNOGS DB frame reports

The `satnogs-db.yml` workflow runs every 30 minutes and can also be started
manually. It uses the repository secret `SATNOGS_API_KEY`. Set the repository
variables `SATNOGS_LATITUDE` and `SATNOGS_LONGITUDE` to the coordinates you
choose to publish, and optionally `SATNOGS_SOURCE` to your callsign or station
name. SatNOGS publishes the source and coordinates with submitted frames.

The workflow reads the sealed public message archive and a small backfill of
previously published frames. It sends a frame to SatNOGS DB's authenticated
SiDS endpoint when the public record contains original hex bytes, a valid
NORAD ID, and a UTC reception timestamp. Unverified frames are labeled as
such in the SiDS `version` field. Known invalid CRCs, identity mismatches,
CW guesses, RF-only observations, IQ captures without frames, and SatNOGS
Network observations are excluded. At most 100 frames are sent per run.
The default observer name for new frames is `kralmurat`.

Successful frame hashes are stored on the `satnogs-report-state` branch so later
runs skip them. Failed requests stay pending. The API key is supplied to the
workflow as an environment variable and is never placed in the repository or
the public archive.

Preview locally without an API key:

```sh
python3 scripts/report_satnogs.py \
  --messages web/data/public/messages \
  --state /tmp/satnogs-report-preview.json
```
