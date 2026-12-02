# Ground Station
[🇹🇷 Türkçe dokümantasyon için tıklayın](#ground-station---türkçe-dokümantasyon)

A multi-satellite ground station project designed to track satellite passes, maintain radio-frequency information, plan listening opportunities...

A multi-satellite ground station project designed to track satellite
passes, maintain radio-frequency information, plan listening
opportunities, and provide a public web dashboard.

The project consists of a Python backend intended to run on a Raspberry
Pi and a static dashboard published through GitHub Pages. Its
architecture is designed to support multiple satellites and radio
protocols rather than focusing on a single mission.

> **Current implementation status:** Satellite catalog updates, orbital
> calculations, pass predictions, radio catalog processing, listening
> schedules, database management, and dry-run capture planning are
> implemented. Real SDR capture is not yet implemented. The current
> application explicitly runs the capture executor in dry-run mode and
> does not communicate with an SDR device or record live IQ samples.

## Contents

-   [Project goals](#project-goals)
-   [Architecture](#architecture)
-   [Repository structure](#repository-structure)
-   [Backend requirements and
    configuration](#backend-requirements-and-configuration)
-   [Runtime operation](#runtime-operation)
-   [Satellite tracking and orbital
    data](#satellite-tracking-and-orbital-data)
-   [Radio-frequency catalog](#radio-frequency-catalog)
-   [Pass prediction and listening
    schedule](#pass-prediction-and-listening-schedule)
-   [RF window selection and capture
    planning](#rf-window-selection-and-capture-planning)
-   [Capture, IQ storage, and decoding
    status](#capture-iq-storage-and-decoding-status)
-   [Database and retention](#database-and-retention)
-   [Public dashboard](#public-dashboard)
-   [Public JSON data contract](#public-json-data-contract)
-   [Testing](#testing)
-   [Running the dashboard locally](#running-the-dashboard-locally)
-   [Deployment with GitHub Pages](#deployment-with-github-pages)
-   [Data integrity, privacy, and
    security](#data-integrity-privacy-and-security)
-   [Current limitations and development
    direction](#current-limitations-and-development-direction)

## Project goals

Ground Station is intended to provide a general-purpose satellite
monitoring and reception platform.

Its main goals are to:

-   Maintain an extensible catalog of satellites and their orbital
    elements.
-   Calculate satellite positions relative to a configurable ground
    station.
-   Predict upcoming satellite passes.
-   Associate satellites with known radio transmitters and frequency
    information.
-   Generate listening tasks from predicted passes and active
    transmitter data.
-   Group compatible tasks into frequency windows for a receiver.
-   Plan capture sessions and maintain their lifecycle in a database.
-   Provide components for IQ recording management, format conversion,
    and message decoding.
-   Publish selected station information and message records through a
    static web dashboard.

The project is not limited to a particular satellite, operator, or
communication protocol. Actual reception depends on satellite
transmissions, visibility, antenna performance, receiver hardware,
frequency coverage, and compatible decoders.

## Architecture

The system is divided into two main parts.

### Raspberry Pi backend

The Python backend is responsible for:

1.  Downloading and loading satellite catalogs.
2.  Loading orbital elements and calculating satellite positions.
3.  Predicting satellite passes for the configured observer location.
4.  Processing radio-frequency catalogs.
5.  Generating listening tasks and RF windows.
6.  Planning capture sessions.
7.  Managing persistent operational data through SQLite.
8.  Running retention operations.

The backend is designed to run as a systemd service.

### Static web dashboard

The dashboard is a static website published through GitHub Pages. It
does not perform orbital calculations, control an SDR, or decode radio
signals in the browser.

It reads public JSON files and presents:

-   Station information and status.
-   Recent reception events and messages.
-   Message archive entries.
-   Individual message details.
-   Satellite, RF, payload, and decoder metadata when supplied by the
    data source.

The dashboard and backend are separate components. Publishing the
website does not automatically connect it to the Raspberry Pi or
transfer operational data.

### Data flow

The intended high-level data flow is:

``` text
External satellite and radio catalogs
                 |
                 v
       SatelliteTracker
                 |
        +--------+--------+
        |                 |
        v                 v
  Orbital elements    RadioCatalog
        |                 |
        v                 |
  Pass prediction         |
        |                 |
        +--------+--------+
                 |
                 v
       ListeningScheduler
                 |
                 v
         Listening tasks
                 |
                 v
          RuntimePlanner
                 |
                 v
         RFWindowSelector
                 |
                 v
       CaptureExecutor
       (currently dry-run)
                 |
                 v
          SQLite database

Selected public JSON data
                 |
                 v
          GitHub repository
                 |
                 v
           GitHub Pages
                 |
                 v
          Static dashboard
```

The diagram describes the architecture and planning flow. It does not
imply that a live SDR recording-to-decoding pipeline is currently
operational.

## Repository structure

The public repository contains the dashboard, backend source modules,
tests, example configuration, and public data files.

``` text
ground-station/
├── .github/
│   └── workflows/
│       └── pages.yml
├── app/
│   ├── main.py
│   ├── satellite_tracker.py
│   ├── radio_catalog.py
│   ├── listening_scheduler.py
│   ├── runtime_planner.py
│   ├── rf_window_selector.py
│   ├── capture_executor.py
│   ├── capture_segment_manager.py
│   ├── database.py
│   ├── retention.py
│   ├── iq_storage.py
│   ├── iq_format_converter.py
│   ├── decoder_pipeline.py
│   ├── decoder_registry.py
│   ├── gr_satellites_decoder.py
│   ├── kiss_parser.py
│   ├── message_archive.py
│   ├── mode_normalizer.py
│   └── simulated_iq_source.py
├── assets/
│   ├── app.js
│   ├── archive.js
│   ├── message.js
│   ├── styles.css
│   └── favicon.svg
├── data/
│   ├── README.md
│   └── public/
│       ├── station.json
│       ├── latest.json
│       └── messages/
│           ├── index.json
│           └── YYYY-MM-DD.json
├── tests/
├── archive.html
├── config.example.json
├── config.example.yaml  # Legacy example; not read by the backend
├── requirements.txt
├── index.html
├── message.html
└── README.md
```

Some runtime configuration and storage paths are specific to the
Raspberry Pi installation and are not represented by the public website
structure.

## Backend requirements and configuration

The backend uses Python and external libraries, including:

-   Skyfield for orbital calculations.
-   Requests for HTTP catalog access.
-   SQLite for persistent operational data.

The application also uses Python standard-library modules for
scheduling, logging, data processing, and storage.

## Backend requirements and installation

### Supported baseline

The backend has been verified on **64-bit Raspberry Pi OS / Debian 13 (Trixie), Python 3.13**. A Raspberry Pi 4 or newer with network access is recommended. Other Linux systems may work, but their Python and system-package versions have not all been tested.

The public repository is sufficient for the application source. **No files from the private operational repository are required to install or initialize a fresh station.** The private repository is not part of this installation procedure.

### Python dependencies

Install the pinned dependencies from the repository root:

```bash
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

`requirements.txt` pins the direct runtime libraries and their relevant transitive dependencies to the versions used by the Raspberry Pi deployment. SQLite and the remaining modules used by the backend are provided by Python's standard library.

### Clean installation

Run these commands on the Raspberry Pi. They assume that `/opt/ground-station` does not already contain another installation:

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip
sudo git clone https://github.com/tayfunmuratipek/ground-station.git /opt/ground-station
sudo chown -R "$USER":"$USER" /opt/ground-station
cd /opt/ground-station
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

Create the private local station configuration from the public example:

```bash
mkdir -p config
cp config.example.json config/station.json
nano config/station.json
```

Set `location.latitude`, `location.longitude`, and `location.elevation_m` to the new station's actual coordinates and elevation. These values must be numeric, not `null`. Set the station name and hostname as appropriate. **Do not commit `config/station.json` or publish the real coordinates.** The file is ignored by `.gitignore`.

### Required gr-satellites SatYAML catalog files

The radio catalog loader requires the `.yml` SatYAML definitions from the upstream `gr-satellites` project. These metadata files are **not included in this repository** and must be installed separately. This step does not build or install GNU Radio or the `gr_satellites` decoder executable; the current backend's catalog/planning startup only needs the YAML definitions and the Python `PyYAML` dependency.

```bash
sudo mkdir -p /var/lib/ground-station/satellites/gr-satellites-satyaml
git clone --depth 1 https://github.com/daniestevez/gr-satellites.git /tmp/gr-satellites
sudo cp /tmp/gr-satellites/python/satyaml/*.yml /var/lib/ground-station/satellites/gr-satellites-satyaml/
sudo chown -R "$USER":"$USER" /var/lib/ground-station
find /var/lib/ground-station/satellites/gr-satellites-satyaml -maxdepth 1 -type f -name '*.yml' | wc -l
```

The final command should report a non-zero number of YAML files. The application raises an error during catalog updating if this directory is missing or contains no `.yml` files. Upstream documentation: [SatYAML files](https://gr-satellites.readthedocs.io/en/latest/satyaml.html).

### First start and verification

Start the backend from the repository root:

```bash
cd /opt/ground-station
.venv/bin/python -m app.main
```

On its first successful run, the application creates the SQLite database and required configured directories, downloads/caches external satellite and radio catalogs, predicts passes, and generates the listening schedule. Internet access is required for the initial catalog downloads. Stop the foreground process with `Ctrl+C` after checking the startup logs.

Run the automated test suite with the built-in `unittest` framework:

```bash
cd /opt/ground-station
.venv/bin/python -m unittest discover -s tests -v
```

### Files created locally

A fresh installation creates operational state locally; it does not need a database, cache, schedule, logs, or backups copied from another station:

- SQLite database: `/var/lib/ground-station/database/groundstation.db`
- Satellite and radio catalog cache: `/var/lib/ground-station/satellites/`
- Listening schedule: `/var/lib/ground-station/archive/listening_schedule.json`
- IQ storage root: `/var/lib/ground-station/raw/` (used by the storage component; live SDR capture is not yet integrated)
- Application log: `/opt/ground-station/logs/ground-station.log`

The `storage` entries in `config/station.json` are created at startup. **Some runtime modules currently use the fixed paths listed above**, so changing those values alone does not relocate the database or scheduler output.

### Optional GNU Radio / gr-satellites decoder installation

Installing the SatYAML files above is sufficient for the current catalog and scheduling startup. It does **not** install the GNU Radio framework or the external `gr_satellites` decoder program. Those are separate system-level components needed for real decoding through the `gr-satellites` integration. The live SDR capture and end-to-end recording/decoder chain are not yet integrated into the main application, so installing the decoder is not required for the current dry-run backend. See the [upstream installation guide](https://gr-satellites.readthedocs.io/en/latest/installation.html) before attempting that separate installation.

### Station configuration

The backend reads its station configuration from:

``` text
/opt/ground-station/config/station.json
```

The configuration includes:

  -----------------------------------------------------------------------
  Section                             Purpose
  ----------------------------------- -----------------------------------
  `station`                           Station name, hostname, timezone,
                                      and application version

  `location`                          Observer latitude, longitude, and
                                      elevation

  `storage`                           Base directory and operational
                                      storage locations

  `sdr`                               Receiver enablement, device
                                      identification, and driver status

  `logging`                           Log level and log directory
  -----------------------------------------------------------------------

The `storage` entries are created at startup, but several runtime modules
currently use fixed paths. The database, satellite cache, schedule, and
IQ storage paths are documented in the installation section above.

The observer location is used for satellite position and pass
calculations. Keep private operational configuration separate from
public website data.

### SDR configuration

The current configuration identifies the intended receiver as an RTL-SDR
Blog V4L device, but SDR operation is disabled:

``` json
{
  "sdr": {
    "enabled": false,
    "device": "RTL-SDR Blog V4L",
    "driver": "pending_hardware"
  }
}
```

Enabling this setting does not by itself provide live reception. A
working hardware adapter and an integrated capture pipeline are still
required.

### systemd service

The backend is configured to run as:

``` text
ground-station.service
```

The deployed service uses:

``` ini
[Unit]
Description=Ground Station Satellite Monitoring Service
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=kralmurat
Group=kralmurat
WorkingDirectory=/opt/ground-station
ExecStart=/opt/ground-station/.venv/bin/python -m app.main
Restart=on-failure
RestartSec=10
KillSignal=SIGTERM
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
```

This is the current deployment configuration, not a universal
installation template. Adapt paths and the service account when
deploying elsewhere.

The application handles `SIGTERM` and `SIGINT` to support a controlled
shutdown.

## Runtime operation

The main application initializes configuration, logging, storage
directories, and the SQLite database before entering its scheduled
runtime loop.

The current task intervals are:

  Operation                       Interval or behavior
  ------------------------------- -------------------------------
  Satellite catalog update        Every 2 hours
  Satellite pass prediction       Every 30 minutes
  Listening schedule generation   Every 5 minutes
  Capture executor check          Every 10 seconds
  Retention processing            At startup and every 24 hours

Some failed operations are retried after a shorter delay.

### Startup sequence

At startup, the application:

1.  Loads `config/station.json`.
2.  Configures console and file logging.
3.  Creates configured storage directories.
4.  Initializes the SQLite database.
5.  Checks the SDR configuration and reports whether reception is
    enabled.
6.  Initializes `SatelliteTracker` and `ListeningScheduler`.
7.  Initializes `CaptureExecutor` in dry-run mode.
8.  Runs the initial catalog, scheduling, and retention tasks.

The main loop continues until it receives a termination signal.

## Satellite tracking and orbital data

The `SatelliteTracker` class uses CelesTrak OMM data and Skyfield to
load orbital elements and calculate satellite positions.

### CelesTrak catalogs

The tracker downloads CSV-formatted OMM catalogs from:

``` text
https://celestrak.org/NORAD/elements/gp.php
```

The configured catalog groups include:

-   Active satellites.
-   Space stations.
-   Weather satellites.
-   Amateur satellites.
-   Science satellites.
-   Earth-resource satellites.
-   CubeSats.
-   Visual satellites.
-   Objects launched within the last 30 days.
-   Meteor-M name search.
-   ISS name search.

The tracker maintains separate local CSV caches for these sources. The
normal cache lifetime is 2 hours.

Downloads are validated before replacing an existing cache. If a
download fails, a previous cache can be retained and used rather than
being discarded.

### SatNOGS orbital fallback

The tracker also uses the SatNOGS orbital API:

``` text
https://db.satnogs.org/api/orbital/
```

This source is used to obtain orbital records for radio-relevant
candidate satellites that are missing from the loaded CelesTrak
catalogs.

The orbital response is cached locally for 24 hours. Records are checked
for valid NORAD identifiers and orbital epochs. Records with epochs more
than 30 days old are treated as stale and are not loaded as current
orbital elements.

### Satellite positions

Skyfield calculates each loaded satellite's topocentric position
relative to the configured observer.

Position results include:

-   Satellite name.
-   NORAD catalogue ID.
-   Azimuth.
-   Elevation.
-   Distance.
-   Whether the satellite is above the horizon.
-   Catalog source membership.

Results are sorted by elevation.

### Pass prediction

The current pass prediction defaults are:

  Parameter                        Default
  --------------------------- ------------
  Prediction horizon              24 hours
  Minimum elevation             10 degrees
  Coarse screening interval      5 minutes

The tracker first performs a coarse visibility screening and then uses
Skyfield event calculations for candidates that pass the screening.

Predicted passes include rise time, maximum elevation, set time,
satellite identity, NORAD ID, and source information. Results are saved
to the database.

Pass prediction is based on available orbital elements. Its accuracy
depends on the freshness and quality of those elements and should not be
treated as a guarantee of reception.

## Radio-frequency catalog

The `RadioCatalog` component combines radio-transmitter information from
several sources:

-   SatNOGS transmitter API.
-   AMSAT frequency data in CSV format.
-   Local `gr-satellites` YAML definitions.

The catalog processing associates known satellites with transmitter and
frequency information, classifies radio candidates, and stores frequency
records for later scheduling.

HTTP catalog files are cached locally. The catalog cache uses a 24-hour
lifetime, and the previous cache can be retained if a new download
fails.

The configured frequency range is:

``` text
500,000 Hz to 1,766,000,000 Hz
```

This is the software's configured processing range. It is not a
statement that the currently installed receiver, antenna, or RF chain
has been tested across the entire range.

Frequency and protocol information can be incomplete or inconsistent
between sources. Unknown values should remain unknown rather than being
inferred without evidence.

## Pass prediction and listening schedule

The `ListeningScheduler` combines predicted satellite passes with active
radio-frequency records.

It considers:

-   Pass rise and set times.
-   Satellite identity and NORAD ID.
-   Active transmitter records.
-   Frequency ranges and center frequencies.
-   Radio modes and normalized mode classifications.
-   Transmitter metadata and source information.
-   Overlapping passes and potential concurrent listening tasks.

Expired passes are excluded. Overlapping passes for the same NORAD ID
may be merged when their overlap is at least 50% of the shorter pass
duration.

The scheduler calculates concurrency and groups compatible frequency
requirements into RF windows.

### RF window generation

The current default planning bandwidth is:

``` text
2,000,000 Hz (2 MHz)
```

This is a planning assumption, not a hardware-verified receiver
bandwidth.

The generated schedule records the proposed frequency window, its center
frequency, required bandwidth, task count, satellite count, and
associated task metadata.

The listening schedule is written to:

``` text
/var/lib/ground-station/archive/listening_schedule.json
```

The JSON file is written through a temporary file followed by an atomic
replacement. Listening tasks are also persisted in SQLite.

## RF window selection and capture planning

The runtime planning components are:

-   `RuntimePlanner`
-   `RFWindowSelector`
-   `CaptureExecutor`

`RuntimePlanner` retrieves listening tasks in a configurable time window
and passes them to `RFWindowSelector`.

The current planner defaults are:

  Parameter                   Default
  -------------------- --------------
  RF bandwidth           2,000,000 Hz
  Lookahead               600 seconds
  Maximum task count              500

`RFWindowSelector` filters expired and incompatible tasks, groups tasks
that fit within the configured frequency window, and scores candidate
selections.

Tasks in one selected window may occur sequentially. They do not have to
share a simultaneous time intersection.

`CaptureExecutor` uses the resulting plan to maintain capture-session
planning records. Session identifiers are deterministic for the same
planned session inputs.

### Current capture behavior

**The capture executor currently operates in dry-run mode.**

The main application initializes it with:

``` python
CaptureExecutor(dry_run=True)
```

In this mode, the executor can inspect plans and record planned session
state in the database. It does not:

-   Connect to an SDR device.
-   Tune receiver hardware.
-   Start live IQ recording.
-   Update listening task statuses as if reception had occurred.
-   Produce real satellite reception observations.

Attempting to initialize the current executor with `dry_run=False`
raises an error because the SDR hardware adapter has not been
implemented.

A planned session is therefore not evidence that a satellite was
received.

## Capture, IQ storage, and decoding status

The repository contains additional components intended to support a
future recording and decoding pipeline.

### Capture segment management

`CaptureSegmentManager` provides database lifecycle operations for
capture segments, including:

-   Creating a segment record.
-   Starting a segment.
-   Completing a segment.
-   Marking a segment as failed.
-   Retrieving segment records.

Segment metadata can include sample rate, center frequency, receiver
device, gain, IQ file path, file size, and error information.

These lifecycle operations exist as software components. They are not
currently driven by a live SDR recording process in the main runtime.

### IQ storage and conversion

The project includes:

-   `iq_storage.py` for IQ storage operations and capacity-related
    handling.
-   `iq_format_converter.py` for IQ chunk format conversion.
-   `simulated_iq_source.py` for simulated IQ input.

The presence of these modules does not mean that real receiver
recordings are currently being generated.

### Decoder components

The decoding-related modules include:

-   `decoder_pipeline.py`
-   `decoder_registry.py`
-   `gr_satellites_decoder.py`
-   `kiss_parser.py`
-   `message_archive.py`
-   `mode_normalizer.py`

The decoder registry describes decoder compatibility, supported
protocols, modulations, data formats, symbol rates, and availability.

The `gr_satellites` integration invokes the external `gr_satellites`
executable using temporary IQ and KISS output files. Decoder
availability depends on the executable and the expected satellite YAML
profiles being installed.

The KISS parser supports incremental frame parsing, frame escaping, and
timestamp control frames.

The message archive component validates and normalizes message records,
including timestamps, satellite identity, frequency, decode status,
payload representation, and metadata.

**Important integration limitation:** These decoder and IQ components
are not yet connected to an operational SDR capture chain in the main
application. They should be understood as implemented building blocks,
not as proof of end-to-end live satellite reception.

## Database and retention

The backend uses SQLite for persistent operational state.

Database operations are centralized in:

``` text
app/database.py
```

The application initializes its database at startup and uses database
functions to persist and retrieve operational records, including
satellite passes, radio frequencies, listening tasks, capture sessions,
capture segments, and messages.

The deployed database is stored under:

``` text
/var/lib/ground-station/database/
```

### Retention policy

The retention component applies the following configured periods:

  Record category      Retention period
  ------------------ ------------------
  Listening tasks                7 days
  Satellite passes               7 days
  Capture sessions              30 days

Retention is not a blanket deletion of all old data.

Listening-task cleanup is limited to eligible terminal statuses.
Capture-session cleanup is restricted to eligible terminal sessions and
includes safeguards for sessions associated with IQ files, segment
files, or messages.

Capture segments are only eligible for cleanup when they are safe to
remove and are not protecting associated IQ files or message records.

Messages, radio-frequency records, and IQ files are not deleted by the
current retention rules.

The retention report supports read-only inspection by default. The main
application explicitly invokes the deletion-enabled retention operation
as part of its scheduled maintenance.

## Public dashboard

The static dashboard is available at:

https://tayfunmuratipek.github.io/ground-station/

It contains three main pages:

### Main dashboard --- `index.html`

The main page displays station information, recent message and reception
data, and links to the message archive and public JSON data.

Its JavaScript loads:

``` text
data/public/station.json
data/public/latest.json
```

### Message archive --- `archive.html`

The archive page combines messages from the latest feed with daily
archive files.

It reads:

``` text
data/public/latest.json
data/public/messages/index.json
data/public/messages/YYYY-MM-DD.json
```

The archive index provides the available daily archive dates.

### Message details --- `message.html`

The message detail page opens an individual message using its message
identifier.

Depending on the available record fields, the page can present:

-   Satellite identity and NORAD ID.
-   Satellite position.
-   RF reception parameters.
-   Raw HEX and ASCII payload.
-   Decoded text or telemetry.
-   CRC information.
-   Receiver and decoder metadata.

Fields not supplied by the data source are shown as unavailable. The
website does not infer missing orbital coordinates or claim that an
unverified message came from a particular satellite.

## Public JSON data contract

The dashboard consumes UTF-8 JSON files from `data/public/`.

  File                         Purpose
  ---------------------------- ---------------------------------------
  `station.json`               Station identity and status
  `latest.json`                Latest messages and reception events
  `messages/index.json`        List of available daily archive dates
  `messages/YYYY-MM-DD.json`   Messages for a specific UTC date

Timestamps should use ISO 8601 UTC representation. UTC timestamps ending
in `Z` are preferred.

The daily archive index uses an `available_days` array. Daily archive
files and the latest feed use a `messages` array.

The dashboard fetches JSON with cache-busting query parameters and
requests that the browser not use a cached response.

### Demo data

The current public data files contain demonstration records.

Demo records must not be interpreted as real satellite observations or
proof of successful reception. Replace them with validated receiver
output only when a real capture and decoding pipeline is operational.

See:

``` text
data/README.md
```

for the public-data-specific guidance.

## Testing

The project uses Python's built-in `unittest` framework.

Run the test suite from the public repository directory:

``` bash
cd /opt/ground-station/web
../.venv/bin/python -m unittest discover -s tests -v
```

Tests should be run after changes to backend modules or shared
functionality.

The test suite validates software behavior. Passing tests does not
establish that an SDR, antenna, RF connection, or live satellite
reception chain is operational.

## Running the dashboard locally

From the repository directory, start Python's static HTTP server:

``` bash
cd /opt/ground-station/web
python3 -m http.server 8000
```

Open:

``` text
http://localhost:8000/
```

Using an HTTP server is recommended because browsers may block JSON
fetch requests when the HTML page is opened directly through a `file://`
URL.

## Deployment with GitHub Pages

The repository includes this workflow:

``` text
.github/workflows/pages.yml
```

The workflow deploys the static website to GitHub Pages when changes are
pushed to the `main` branch. It can also be started manually through
GitHub Actions.

To configure GitHub Pages:

1.  Open the repository on GitHub.
2.  Go to **Settings → Pages**.
3.  Under **Build and deployment**, select **GitHub Actions**.
4.  Push changes to `main`, or run the deployment workflow manually.
5.  Check the workflow result in the repository's **Actions** tab.

The published dashboard URL is:

https://tayfunmuratipek.github.io/ground-station/

The workflow publishes the repository content as a static site. It does
not install or run the Raspberry Pi backend.

## Data integrity, privacy, and security

Only publish data that is appropriate for public access.

-   Never place GitHub tokens, passwords, API secrets, or other
    credentials in browser JavaScript or public JSON.
-   Do not publish private operational configuration.
-   Do not publish raw IQ recordings through the public dashboard
    repository.
-   Do not publish private or unauthorized communications.
-   Do not identify a satellite or protocol from uncertain data.
-   Preserve the distinction between demonstration data, planned capture
    sessions, and verified reception records.
-   Keep operational databases, logs, backups, and raw recordings in
    protected storage rather than the public website.

Public message records should be validated before publication.

## Current limitations and development direction

The current project provides a foundation for a multi-satellite ground
station, but several stages remain distinct.

### Implemented software capabilities

-   CelesTrak catalog download and local caching.
-   SatNOGS orbital-data fallback.
-   Satellite position calculations with Skyfield.
-   Satellite pass prediction.
-   Radio catalog processing from SatNOGS, AMSAT, and `gr-satellites`
    data.
-   Listening task and RF window generation.
-   Runtime capture planning.
-   Dry-run capture-session management.
-   SQLite persistence and retention handling.
-   IQ storage and conversion components.
-   Decoder registry, `gr_satellites` integration, KISS parsing, and
    message validation components.
-   Static dashboard, message archive, and message detail pages.
-   GitHub Pages deployment workflow.
-   Automated tests using `unittest`.

### Not yet operational

-   Live SDR hardware control.
-   Actual RF tuning and IQ capture.
-   Automatic creation of recording segments from live SDR sessions.
-   End-to-end integration of live recordings with the decoder pipeline.
-   Verified real-world reception and decoded message publication.

The next major engineering stage is to implement and validate the SDR
hardware adapter, connect it to the capture and segment lifecycle, and
then integrate recorded IQ data with the decoder pipeline. Hardware
testing must verify the actual receiver bandwidth, supported sample
rates, frequency behavior, gain settings, and recording reliability.

Until those stages are completed, the system should be described as a
satellite tracking, pass prediction, radio catalog, listening-planning,
and dashboard platform with dry-run capture planning --- not as a fully
operational satellite receiver.

------------------------------------------------------------------------

## Ground Station - Türkçe Dokümantasyon

Çoklu uydu takibi, uydu geçişlerinin hesaplanması, radyo frekans
bilgilerinin yönetilmesi, dinleme fırsatlarının planlanması ve herkese
açık bir web paneli sunulması amacıyla geliştirilen bir yer istasyonu
projesidir.

Proje, Raspberry Pi üzerinde çalışması hedeflenen bir Python backend'i
ve GitHub Pages üzerinden yayınlanan statik bir web panelinden oluşur.
Mimari tek bir uyduya veya göreve odaklanmak yerine farklı uyduları ve
radyo protokollerini destekleyecek şekilde tasarlanmıştır.

> **Mevcut geliştirme durumu:** Uydu kataloglarının güncellenmesi,
> yörünge hesaplamaları, geçiş tahminleri, radyo kataloğu işleme,
> dinleme programı oluşturma, veritabanı yönetimi ve dry-run capture
> planlaması uygulanmıştır. Gerçek SDR kaydı henüz uygulanmamıştır.
> Mevcut uygulama capture executor bileşenini açıkça dry-run modunda
> çalıştırır; SDR cihazıyla iletişim kurmaz ve canlı IQ örnekleri
> kaydetmez.

## İçindekiler

-   [Projenin amaçları](#projenin-amaçları)
-   [Mimari](#mimari)
-   [Repository yapısı](#repository-yapısı)
-   [Backend gereksinimleri ve
    yapılandırma](#backend-gereksinimleri-ve-yapılandırma)
-   [Çalışma düzeni](#çalışma-düzeni)
-   [Uydu takibi ve yörünge verileri](#uydu-takibi-ve-yörünge-verileri)
-   [Radyo frekans kataloğu](#radyo-frekans-kataloğu)
-   [Geçiş tahmini ve dinleme
    programı](#geçiş-tahmini-ve-dinleme-programı)
-   [RF pencere seçimi ve capture
    planlaması](#rf-pencere-seçimi-ve-capture-planlaması)
-   [Capture, IQ depolama ve decoding
    durumu](#capture-iq-depolama-ve-decoding-durumu)
-   [Veritabanı ve veri saklama
    politikası](#veritabanı-ve-veri-saklama-politikası)
-   [Herkese açık web paneli](#herkese-açık-web-paneli)
-   [Herkese açık JSON veri
    sözleşmesi](#herkese-açık-json-veri-sözleşmesi)
-   [Testler](#testler)
-   [Web panelini yerel ortamda
    çalıştırma](#web-panelini-yerel-ortamda-çalıştırma)
-   [GitHub Pages ile yayınlama](#github-pages-ile-yayınlama)
-   [Veri bütünlüğü, gizlilik ve
    güvenlik](#veri-bütünlüğü-gizlilik-ve-güvenlik)
-   [Mevcut kısıtlamalar ve geliştirme
    yönü](#mevcut-kısıtlamalar-ve-geliştirme-yönü)

## Projenin amaçları

Ground Station, genel amaçlı bir uydu izleme ve sinyal alma platformu
olarak tasarlanmıştır.

Temel hedefleri:

-   Genişletilebilir bir uydu ve yörünge elemanı kataloğu tutmak.
-   Yapılandırılmış yer istasyonu konumuna göre uydu pozisyonlarını
    hesaplamak.
-   Yaklaşan uydu geçişlerini tahmin etmek.
-   Uyduları bilinen radyo vericileri ve frekans bilgileriyle
    ilişkilendirmek.
-   Tahmin edilen geçişlerden ve aktif verici bilgilerinden dinleme
    görevleri oluşturmak.
-   Uyumlu görevleri bir alıcının kullanabileceği frekans pencerelerinde
    gruplamak.
-   Capture oturumlarını planlamak ve yaşam döngülerini veritabanında
    yönetmek.
-   IQ kayıt yönetimi, format dönüştürme ve mesaj decoding işlemleri
    için bileşenler sağlamak.
-   Seçilmiş istasyon bilgilerini ve mesaj kayıtlarını statik web paneli
    üzerinden yayınlamak.

Proje belirli bir uydu, operatör veya haberleşme protokolüyle sınırlı
değildir. Gerçek sinyal alımı; uydu yayınlarına, görünürlüğe, anten
performansına, alıcı donanımına, frekans kapsamına ve uyumlu
decoder'lara bağlıdır.

## Mimari

Sistem iki ana bölüme ayrılmıştır.

### Raspberry Pi backend

Python backend şu işlemlerden sorumludur:

1.  Uydu kataloglarını indirmek ve yüklemek.
2.  Yörünge elemanlarını yüklemek ve uydu pozisyonlarını hesaplamak.
3.  Yapılandırılmış gözlemci konumu için uydu geçişlerini tahmin etmek.
4.  Radyo frekans kataloglarını işlemek.
5.  Dinleme görevleri ve RF pencereleri oluşturmak.
6.  Capture oturumlarını planlamak.
7.  SQLite üzerinden operasyonel verileri kalıcı olarak saklamak ve
    yönetmek.
8.  Veri saklama ve temizleme işlemlerini yürütmek.

Backend'in systemd servisi olarak çalışması hedeflenmiştir.

### Statik web paneli

Web paneli GitHub Pages üzerinden yayınlanan statik bir web sitesidir.
Tarayıcıda yörünge hesabı yapmaz, SDR kontrol etmez ve radyo
sinyallerini decode etmez.

Herkese açık JSON dosyalarını okuyarak şu bilgileri sunar:

-   İstasyon bilgileri ve durumu.
-   Son sinyal alım olayları ve mesajlar.
-   Mesaj arşivi kayıtları.
-   Tekil mesaj detayları.
-   Veri kaynağında mevcutsa uydu, RF, payload ve decoder metadata
    bilgileri.

Web paneli ile backend birbirinden ayrı bileşenlerdir. Web sitesinin
yayınlanması Raspberry Pi'ye otomatik bağlantı kurmaz veya operasyonel
verileri kendiliğinden aktarmamaktadır.

### Veri akışı

Sistemin üst düzey hedeflenen veri akışı şöyledir:

``` text
Harici uydu ve radyo katalogları
                 |
                 v
       SatelliteTracker
                 |
        +--------+--------+
        |                 |
        v                 v
  Yörünge elemanları  RadioCatalog
        |                 |
        v                 |
  Geçiş tahmini           |
        |                 |
        +--------+--------+
                 |
                 v
       ListeningScheduler
                 |
                 v
          Dinleme görevleri
                 |
                 v
          RuntimePlanner
                 |
                 v
         RFWindowSelector
                 |
                 v
         CaptureExecutor
          (şu anda dry-run)
                 |
                 v
          SQLite veritabanı

Seçilmiş herkese açık JSON verileri
                 |
                 v
           GitHub repository
                 |
                 v
             GitHub Pages
                 |
                 v
          Statik web paneli
```

Bu şema mimariyi ve planlama akışını açıklar. Canlı SDR kayıtlarından
decoding işlemine kadar çalışan bir hattın şu anda mevcut olduğu
anlamına gelmez.

## Repository yapısı

Herkese açık repository; web panelini, backend kaynak modüllerini,
testleri, örnek yapılandırmayı ve herkese açık veri dosyalarını içerir.

``` text
ground-station/
├── .github/
│   └── workflows/
│       └── pages.yml
├── app/
│   ├── main.py
│   ├── satellite_tracker.py
│   ├── radio_catalog.py
│   ├── listening_scheduler.py
│   ├── runtime_planner.py
│   ├── rf_window_selector.py
│   ├── capture_executor.py
│   ├── capture_segment_manager.py
│   ├── database.py
│   ├── retention.py
│   ├── iq_storage.py
│   ├── iq_format_converter.py
│   ├── decoder_pipeline.py
│   ├── decoder_registry.py
│   ├── gr_satellites_decoder.py
│   ├── kiss_parser.py
│   ├── message_archive.py
│   ├── mode_normalizer.py
│   └── simulated_iq_source.py
├── assets/
│   ├── app.js
│   ├── archive.js
│   ├── message.js
│   ├── styles.css
│   └── favicon.svg
├── data/
│   ├── README.md
│   └── public/
│       ├── station.json
│       ├── latest.json
│       └── messages/
│           ├── index.json
│           └── YYYY-MM-DD.json
├── tests/
├── archive.html
├── config.example.json
├── config.example.yaml  # Legacy example; not read by the backend
├── requirements.txt
├── index.html
├── message.html
└── README.md
```

Bazı çalışma zamanı yapılandırmaları ve depolama yolları Raspberry Pi
kurulumuna özeldir ve herkese açık web sitesi yapısında bulunmaz.

## Backend gereksinimleri ve yapılandırma

Backend Python kullanır. Başlıca harici kütüphaneler:

-   Yörünge hesaplamaları için Skyfield.
-   HTTP katalog erişimi için Requests.
-   Kalıcı operasyonel veri için SQLite.

Uygulama ayrıca zamanlama, loglama, veri işleme ve depolama için Python
standart kütüphanelerini kullanır.

## Backend gereksinimleri ve kurulum

### Desteklenen temel ortam

Backend, **64-bit Raspberry Pi OS / Debian 13 (Trixie), Python 3.13** üzerinde doğrulanmıştır. Ağ bağlantısı olan Raspberry Pi 4 veya daha yeni bir cihaz önerilir. Diğer Linux sistemleri çalışabilir; ancak tüm Python ve sistem paketi sürümleri test edilmiş değildir.

Uygulamayı kurmak ve ilk kez başlatmak için public repository tek başına yeterlidir. **Yeni bir istasyon kurulumu için private repository'deki hiçbir dosyaya ihtiyaç yoktur.** Bu kurulum adımlarında private repository kullanılmaz.

### Python bağımlılıkları

Repository ana dizininde sabitlenmiş bağımlılıkları yükleyin:

```bash
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

`requirements.txt`, Raspberry Pi kurulumunda kullanılan doğrudan Python bağımlılıklarını ve ilgili alt bağımlılıkları sabit sürümlerde tanımlar. SQLite ve backend'in kullandığı diğer modüller Python standart kütüphanesinden gelir.

### Temiz kurulum

Aşağıdaki komutları Raspberry Pi üzerinde çalıştırın. Komutlar `/opt/ground-station` dizininin henüz başka bir kurulum içermediğini varsayar:

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip
sudo git clone https://github.com/tayfunmuratipek/ground-station.git /opt/ground-station
sudo chown -R "$USER":"$USER" /opt/ground-station
cd /opt/ground-station
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

Public örnek dosyadan yerel ve özel istasyon yapılandırmasını oluşturun:

```bash
mkdir -p config
cp config.example.json config/station.json
nano config/station.json
```

`location.latitude`, `location.longitude` ve `location.elevation_m` alanlarını yeni istasyonun gerçek koordinatları ve rakımıyla değiştirin. Bu değerler `null` değil, sayısal olmalıdır. İstasyon adını ve hostname değerini de düzenleyin. **`config/station.json` dosyasını Git'e eklemeyin ve gerçek koordinatları yayınlamayın.** Bu dosya `.gitignore` içinde hariç tutulmuştur.

### Gerekli gr-satellites SatYAML katalog dosyaları

Radyo kataloğu yükleyicisi, upstream `gr-satellites` projesindeki `.yml` SatYAML tanımlarına ihtiyaç duyar. Bu metadata dosyaları **bu repository'ye dahil değildir** ve ayrıca kurulmalıdır. Bu adım GNU Radio'yu veya `gr_satellites` decoder çalıştırılabilir dosyasını derleyip kurmaz; mevcut backend'in katalog ve planlama başlangıcı için yalnızca YAML tanımları ve Python `PyYAML` bağımlılığı gerekir.

```bash
sudo mkdir -p /var/lib/ground-station/satellites/gr-satellites-satyaml
git clone --depth 1 https://github.com/daniestevez/gr-satellites.git /tmp/gr-satellites
sudo cp /tmp/gr-satellites/python/satyaml/*.yml /var/lib/ground-station/satellites/gr-satellites-satyaml/
sudo chown -R "$USER":"$USER" /var/lib/ground-station
find /var/lib/ground-station/satellites/gr-satellites-satyaml -maxdepth 1 -type f -name '*.yml' | wc -l
```

Son komut sıfırdan büyük bir YAML dosya sayısı göstermelidir. Bu dizin yoksa veya içinde `.yml` dosyası bulunmuyorsa uygulama katalog güncellemesi sırasında hata verir. Upstream dokümantasyonu: [SatYAML dosyaları](https://gr-satellites.readthedocs.io/en/latest/satyaml.html).

### İlk çalıştırma ve doğrulama

Backend'i repository ana dizininden başlatın:

```bash
cd /opt/ground-station
.venv/bin/python -m app.main
```

İlk başarılı çalıştırmada uygulama SQLite veritabanını ve yapılandırılmış dizinleri oluşturur; harici uydu ve radyo kataloglarını indirip önbelleğe alır, geçiş tahminleri yapar ve dinleme programını üretir. İlk katalog indirmeleri için internet bağlantısı gerekir. Başlangıç loglarını kontrol ettikten sonra foreground işlemini `Ctrl+C` ile durdurabilirsiniz.

Yerleşik `unittest` framework'üyle otomatik testleri çalıştırın:

```bash
cd /opt/ground-station
.venv/bin/python -m unittest discover -s tests -v
```

### Yerel olarak oluşturulan dosyalar

Temiz kurulum operasyonel verileri yerel olarak oluşturur; başka bir istasyondan veritabanı, önbellek, dinleme programı, log veya yedek kopyalamanız gerekmez:

- SQLite veritabanı: `/var/lib/ground-station/database/groundstation.db`
- Uydu ve radyo katalog önbelleği: `/var/lib/ground-station/satellites/`
- Dinleme programı: `/var/lib/ground-station/archive/listening_schedule.json`
- IQ depolama ana dizini: `/var/lib/ground-station/raw/` (depolama bileşeni tarafından kullanılır; canlı SDR kaydı henüz entegre değildir)
- Uygulama logu: `/opt/ground-station/logs/ground-station.log`

`config/station.json` içindeki `storage` alanları başlangıçta oluşturulur. **Ancak bazı runtime modülleri şu anda yukarıda listelenen sabit yolları kullanır**; yalnızca bu yapılandırma değerlerini değiştirmek veritabanını veya scheduler çıktısını başka bir konuma taşımaz.

### İsteğe bağlı GNU Radio / gr-satellites decoder kurulumu

Yukarıdaki SatYAML dosyalarını kurmak mevcut katalog ve planlama başlangıcı için yeterlidir. Bu işlem GNU Radio framework'ünü veya harici `gr_satellites` decoder programını kurmaz. Bunlar `gr-satellites` entegrasyonuyla gerçek decoding yapmak için gereken ayrı sistem bileşenleridir. Canlı SDR kaydı ve uçtan uca kayıt/decoder hattı henüz ana uygulamaya entegre edilmediğinden, mevcut dry-run backend için decoder kurulumu zorunlu değildir. Ayrı kuruluma başlamadan önce [upstream kurulum rehberini](https://gr-satellites.readthedocs.io/en/latest/installation.html) inceleyin.

### İstasyon yapılandırması

Backend yapılandırmasını şu dosyadan okur:

``` text
/opt/ground-station/config/station.json
```

Yapılandırma şu bölümleri içerir:

  Bölüm        Amacı
  ------------ -----------------------------------------------------------
  `station`    İstasyon adı, hostname, saat dilimi ve uygulama sürümü
  `location`   Gözlemci enlemi, boylamı ve rakımı
  `storage`    Ana dizin ve operasyonel depolama konumları
  `sdr`        Alıcı etkinleştirme durumu, cihaz tanımı ve driver durumu
  `logging`    Log seviyesi ve log dizini

`storage` alanları başlangıçta dizin oluşturmak için kullanılır; ancak bazı
runtime modülleri şu anda sabit yollar kullanır. Veritabanı, uydu önbelleği,
dinleme programı ve IQ depolama yolları yukarıdaki kurulum bölümünde açıklanmıştır.

Gözlemci konumu uydu pozisyonu ve geçiş hesaplamalarında kullanılır.
Özel operasyonel yapılandırmayı herkese açık web verilerinden ayrı
tutun.

### SDR yapılandırması

Mevcut yapılandırmada hedeflenen alıcı RTL-SDR Blog V4L olarak
tanımlanmıştır, ancak SDR kullanımı devre dışıdır:

``` json
{
  "sdr": {
    "enabled": false,
    "device": "RTL-SDR Blog V4L",
    "driver": "pending_hardware"
  }
}
```

Bu ayarı etkinleştirmek tek başına canlı sinyal alımı sağlamaz. Çalışan
bir donanım adaptörü ve entegre edilmiş capture hattı hâlâ gereklidir.

### systemd servisi

Backend şu servis adıyla çalışacak şekilde yapılandırılmıştır:

``` text
ground-station.service
```

Mevcut kurulumda kullanılan servis tanımı:

``` ini
[Unit]
Description=Ground Station Satellite Monitoring Service
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=kralmurat
Group=kralmurat
WorkingDirectory=/opt/ground-station
ExecStart=/opt/ground-station/.venv/bin/python -m app.main
Restart=on-failure
RestartSec=10
KillSignal=SIGTERM
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
```

Bu tanım mevcut kurulumun yapılandırmasıdır; her kurulum için evrensel
bir şablon değildir. Başka bir cihaza kurarken yolları ve servis
kullanıcısını uyarlayın.

Uygulama kontrollü kapanışı desteklemek için `SIGTERM` ve `SIGINT`
sinyallerini işler.

## Çalışma düzeni

Ana uygulama zamanlanmış çalışma döngüsüne girmeden önce yapılandırmayı,
loglamayı, depolama dizinlerini ve SQLite veritabanını hazırlar.

Mevcut görev aralıkları:

  İşlem                        Aralık veya davranış
  ---------------------------- ----------------------------------
  Uydu kataloğu güncelleme     Her 2 saatte bir
  Uydu geçiş tahmini           Her 30 dakikada bir
  Dinleme programı oluşturma   Her 5 dakikada bir
  Capture executor kontrolü    Her 10 saniyede bir
  Veri saklama işlemi          Başlangıçta ve her 24 saatte bir

Bazı başarısız işlemler daha kısa bir gecikmeyle yeniden denenir.

### Başlangıç sırası

Uygulama başlangıçta:

1.  `config/station.json` dosyasını yükler.
2.  Konsol ve dosya loglamasını yapılandırır.
3.  Yapılandırılmış depolama dizinlerini oluşturur.
4.  SQLite veritabanını başlatır.
5.  SDR yapılandırmasını kontrol eder ve sinyal alımının etkin olup
    olmadığını bildirir.
6.  `SatelliteTracker` ve `ListeningScheduler` bileşenlerini başlatır.
7.  `CaptureExecutor` bileşenini dry-run modunda başlatır.
8.  İlk katalog, planlama ve veri saklama işlemlerini yürütür.

Ana döngü bir sonlandırma sinyali alana kadar çalışmaya devam eder.

## Uydu takibi ve yörünge verileri

`SatelliteTracker` sınıfı, yörünge elemanlarını yüklemek ve uydu
pozisyonlarını hesaplamak için CelesTrak OMM verilerini ve Skyfield
kütüphanesini kullanır.

### CelesTrak katalogları

Tracker, CSV biçimindeki OMM kataloglarını şu adresten indirir:

``` text
https://celestrak.org/NORAD/elements/gp.php
```

Yapılandırılmış katalog grupları:

-   Aktif uydular.
-   Uzay istasyonları.
-   Meteoroloji uyduları.
-   Amatör uydular.
-   Bilimsel uydular.
-   Dünya kaynakları uyduları.
-   CubeSat'ler.
-   Görsel gözlem uyduları.
-   Son 30 gün içinde fırlatılan nesneler.
-   Meteor-M isim araması.
-   ISS isim araması.

Tracker bu kaynaklar için ayrı yerel CSV önbellekleri tutar. Normal
önbellek süresi 2 saattir.

İndirilen dosya mevcut önbelleğin yerini almadan önce doğrulanır.
İndirme başarısız olursa önceki önbellek silinmek yerine korunup
kullanılabilir.

### SatNOGS yörünge verisi alternatifi

Tracker ayrıca SatNOGS orbital API kaynağını kullanır:

``` text
https://db.satnogs.org/api/orbital/
```

Bu kaynak, yüklenen CelesTrak kataloglarında bulunmayan ancak radyo
açısından aday olan uyduların yörünge kayıtlarını elde etmek için
kullanılır.

Yörünge yanıtı yerel olarak 24 saat önbelleğe alınır. Kayıtlar geçerli
NORAD kimlikleri ve yörünge epoch değerleri açısından kontrol edilir.
Epoch tarihi 30 günden eski olan kayıtlar eski kabul edilir ve güncel
yörünge elemanı olarak yüklenmez.

### Uydu pozisyonları

Skyfield, yüklenen her uydunun yapılandırılmış gözlemciye göre
topocentric pozisyonunu hesaplar.

Pozisyon sonuçları şunları içerir:

-   Uydu adı.
-   NORAD katalog kimliği.
-   Azimut.
-   Elevation.
-   Mesafe.
-   Uydunun ufkun üzerinde olup olmadığı.
-   Katalog kaynak bilgileri.

Sonuçlar elevation değerine göre sıralanır.

### Geçiş tahmini

Mevcut geçiş tahmini varsayılanları:

  Parametre             Varsayılan
  ------------------- ------------
  Tahmin süresi            24 saat
  Minimum elevation      10 derece
  Ön tarama aralığı       5 dakika

Tracker önce kaba bir görünürlük taraması yapar. Ardından bu taramayı
geçen adaylar için Skyfield olay hesaplamalarını kullanır.

Tahmin edilen geçişler yükselme zamanı, maksimum elevation, batış
zamanı, uydu kimliği, NORAD ID ve kaynak bilgilerini içerir. Sonuçlar
veritabanına kaydedilir.

Geçiş tahmini mevcut yörünge elemanlarına dayanır. Doğruluk, bu
elemanların güncelliğine ve kalitesine bağlıdır; başarılı sinyal
alımının garantisi olarak değerlendirilmemelidir.

## Radyo frekans kataloğu

`RadioCatalog` bileşeni çeşitli kaynaklardan radyo vericisi bilgilerini
birleştirir:

-   SatNOGS transmitter API.
-   CSV biçimindeki AMSAT frekans verileri.
-   Yerel `gr-satellites` YAML tanımları.

Katalog işleme işlemi bilinen uyduları verici ve frekans bilgileriyle
ilişkilendirir, radyo adaylarını sınıflandırır ve frekans kayıtlarını
sonraki planlama işlemleri için saklar.

HTTP katalog dosyaları yerel olarak önbelleğe alınır. Katalog
önbelleğinin süresi 24 saattir. Yeni indirme başarısız olursa önceki
önbellek korunabilir.

Yapılandırılmış frekans aralığı:

``` text
500,000 Hz – 1,766,000,000 Hz
```

Bu değer yazılımın yapılandırılmış işleme aralığıdır. Mevcut alıcının,
antenin veya RF zincirinin tüm aralıkta test edildiği anlamına gelmez.

Frekans ve protokol bilgileri kaynaklar arasında eksik veya tutarsız
olabilir. Bilinmeyen değerler kanıt olmadan tahmin edilmek yerine
bilinmiyor olarak bırakılmalıdır.

## Geçiş tahmini ve dinleme programı

`ListeningScheduler`, tahmin edilen uydu geçişlerini aktif radyo frekans
kayıtlarıyla birleştirir.

Şu bilgileri değerlendirir:

-   Geçiş yükselme ve batış zamanları.
-   Uydu kimliği ve NORAD ID.
-   Aktif verici kayıtları.
-   Frekans aralıkları ve merkez frekansları.
-   Radyo modları ve normalize edilmiş mod sınıfları.
-   Verici metadata ve kaynak bilgileri.
-   Çakışan geçişler ve olası eşzamanlı dinleme görevleri.

Süresi dolmuş geçişler hariç tutulur. Aynı NORAD ID'ye ait çakışan
geçişler, çakışma kısa olan geçiş süresinin en az yüzde 50'siyse
birleştirilebilir.

Scheduler eşzamanlı görev sayısını hesaplar ve uyumlu frekans
gereksinimlerini RF pencerelerinde gruplandırır.

### RF pencere oluşturma

Mevcut varsayılan planlama bant genişliği:

``` text
2,000,000 Hz (2 MHz)
```

Bu değer planlama varsayımıdır; donanım üzerinde doğrulanmış alıcı bant
genişliği değildir.

Oluşturulan program önerilen frekans penceresini, merkez frekansını,
gerekli bant genişliğini, görev sayısını, uydu sayısını ve ilgili görev
metadata bilgilerini kaydeder.

Dinleme programı şu konuma yazılır:

``` text
/var/lib/ground-station/archive/listening_schedule.json
```

JSON dosyası önce geçici bir dosyaya yazılır ve ardından atomik olarak
değiştirilir. Dinleme görevleri ayrıca SQLite veritabanında saklanır.

## RF pencere seçimi ve capture planlaması

Çalışma zamanı planlama bileşenleri:

-   `RuntimePlanner`
-   `RFWindowSelector`
-   `CaptureExecutor`

`RuntimePlanner`, belirlenmiş zaman penceresindeki dinleme görevlerini
veritabanından alır ve `RFWindowSelector` bileşenine iletir.

Mevcut planner varsayılanları:

  Parametre                           Varsayılan
  ------------------------------- --------------
  RF bant genişliği                 2,000,000 Hz
  İleriye dönük planlama süresi       600 saniye
  Maksimum görev sayısı                      500

`RFWindowSelector`, süresi dolmuş ve uyumsuz görevleri filtreler;
yapılandırılmış frekans penceresine sığan görevleri gruplandırır ve aday
seçimleri puanlar.

Aynı seçilmiş penceredeki görevler art arda gerçekleşebilir. Hepsinin
aynı anda gerçekleşmesi gerekmez.

`CaptureExecutor`, oluşturulan planı kullanarak capture oturumlarının
planlama kayıtlarını yönetir. Aynı planlama girdileri için oturum
kimlikleri deterministik olarak oluşturulur.

### Mevcut capture davranışı

**Capture executor şu anda dry-run modunda çalışmaktadır.**

Ana uygulama bileşeni şu şekilde başlatır:

``` python
CaptureExecutor(dry_run=True)
```

Bu modda executor planları inceleyebilir ve planlanan oturum durumunu
veritabanına kaydedebilir. Ancak şunları yapmaz:

-   SDR cihazına bağlanmak.
-   Alıcı donanımını frekansa ayarlamak.
-   Canlı IQ kaydı başlatmak.
-   Dinleme görevlerinin durumlarını sinyal alınmış gibi güncellemek.
-   Gerçek uydu sinyal alım gözlemleri üretmek.

Mevcut executor'ı `dry_run=False` ile başlatmaya çalışmak hata
oluşturur; çünkü SDR donanım adaptörü henüz uygulanmamıştır.

Dolayısıyla planlanmış bir oturum, bir uydudan sinyal alındığının kanıtı
değildir.

## Capture, IQ depolama ve decoding durumu

Repository, gelecekteki kayıt ve decoding hattını desteklemek amacıyla
ek bileşenler içerir.

### Capture segment yönetimi

`CaptureSegmentManager`, capture segmentleri için aşağıdaki veritabanı
yaşam döngüsü işlemlerini sağlar:

-   Segment kaydı oluşturma.
-   Segmenti başlatma.
-   Segmenti tamamlama.
-   Segmenti başarısız olarak işaretleme.
-   Segment kayıtlarını listeleme.

Segment metadata bilgileri sample rate, merkez frekansı, alıcı cihazı,
gain, IQ dosya yolu, dosya boyutu ve hata bilgilerini içerebilir.

Bu yaşam döngüsü işlemleri yazılım bileşenleri olarak mevcuttur. Ancak
ana çalışma döngüsünde canlı bir SDR kayıt işlemi tarafından henüz
kullanılmamaktadır.

### IQ depolama ve dönüştürme

Proje şu bileşenleri içerir:

-   IQ depolama işlemleri ve kapasite yönetimi için `iq_storage.py`.
-   IQ chunk format dönüştürme işlemleri için `iq_format_converter.py`.
-   Simüle edilmiş IQ girdisi için `simulated_iq_source.py`.

Bu modüllerin bulunması gerçek alıcı kayıtlarının şu anda üretildiği
anlamına gelmez.

### Decoder bileşenleri

Decoding ile ilgili modüller:

-   `decoder_pipeline.py`
-   `decoder_registry.py`
-   `gr_satellites_decoder.py`
-   `kiss_parser.py`
-   `message_archive.py`
-   `mode_normalizer.py`

Decoder registry; decoder uyumluluğunu, desteklenen protokolleri,
modülasyonları, veri formatlarını, symbol rate değerlerini ve
kullanılabilirlik durumunu tanımlar.

`gr_satellites` entegrasyonu, geçici IQ ve KISS çıktı dosyaları
kullanarak harici `gr_satellites` executable dosyasını çalıştırır.
Decoder'ın kullanılabilir olması için executable ve beklenen uydu YAML
profillerinin kurulu olması gerekir.

KISS parser artımlı frame ayrıştırmayı, frame escaping işlemlerini ve
timestamp kontrol frame'lerini destekler.

Message archive bileşeni; timestamp, uydu kimliği, frekans, decode
durumu, payload gösterimi ve metadata dahil olmak üzere mesaj
kayıtlarını doğrular ve normalize eder.

**Önemli entegrasyon kısıtlaması:** Bu decoder ve IQ bileşenleri henüz
ana uygulamadaki çalışan SDR capture hattına bağlanmamıştır. Bunlar
uygulanmış yazılım yapı taşlarıdır; uçtan uca canlı uydu sinyali
alımının kanıtı değildir.

## Veritabanı ve veri saklama politikası

Backend operasyonel durumu kalıcı olarak saklamak için SQLite kullanır.

Veritabanı işlemleri şu dosyada merkezi olarak yönetilir:

``` text
app/database.py
```

Uygulama başlangıçta veritabanını hazırlar. Uydu geçişleri, radyo
frekansları, dinleme görevleri, capture oturumları, capture segmentleri
ve mesajlar dahil olmak üzere operasyonel kayıtları saklamak ve
sorgulamak için veritabanı fonksiyonlarını kullanır.

Mevcut kurulumdaki veritabanı şu dizinde bulunur:

``` text
/var/lib/ground-station/database/
```

### Veri saklama politikası

Retention bileşeninin yapılandırılmış süreleri:

  Kayıt kategorisi       Saklama süresi
  -------------------- ----------------
  Dinleme görevleri               7 gün
  Uydu geçişleri                  7 gün
  Capture oturumları             30 gün

Retention işlemi eski olan tüm verileri koşulsuz silmez.

Dinleme görevi temizliği yalnızca uygun terminal durumundaki kayıtlarla
sınırlıdır. Capture oturumu temizliği de uygun terminal durumundaki
oturumlarla sınırlıdır ve IQ dosyaları, segment dosyaları veya
mesajlarla ilişkili oturumları koruyan kontroller içerir.

Capture segmentleri yalnızca silinmeleri güvenliyse ve ilişkili IQ
dosyalarını veya mesaj kayıtlarını korumak zorunda değillerse
temizlenmeye uygundur.

Mevcut retention kuralları mesajları, radyo frekans kayıtlarını ve IQ
dosyalarını silmez.

Retention raporu varsayılan olarak salt okunur incelemeyi destekler. Ana
uygulama zamanlanmış bakım sırasında silme etkinleştirilmiş retention
işlemini açıkça çağırır.

## Herkese açık web paneli

Statik web paneli şu adreste yayınlanır:

https://tayfunmuratipek.github.io/ground-station/

Üç ana sayfadan oluşur:

### Ana panel --- `index.html`

Ana sayfa istasyon bilgilerini, son mesaj ve sinyal alım verilerini ve
mesaj arşivi ile herkese açık JSON verilerine bağlantıları gösterir.

JavaScript şu dosyaları yükler:

``` text
data/public/station.json
data/public/latest.json
```

### Mesaj arşivi --- `archive.html`

Arşiv sayfası son mesaj akışını günlük arşiv dosyalarıyla birleştirir.

Şu dosyaları okur:

``` text
data/public/latest.json
data/public/messages/index.json
data/public/messages/YYYY-MM-DD.json
```

Arşiv indeksi mevcut günlük arşiv tarihlerini sağlar.

### Mesaj detayları --- `message.html`

Mesaj detay sayfası, mesaj kimliğini kullanarak tekil bir mesajı açar.

Kayıtta mevcut olan alanlara bağlı olarak sayfa şu bilgileri sunabilir:

-   Uydu kimliği ve NORAD ID.
-   Uydu pozisyonu.
-   RF sinyal alım parametreleri.
-   Ham HEX ve ASCII payload.
-   Decode edilmiş metin veya telemetri.
-   CRC bilgisi.
-   Alıcı ve decoder metadata bilgileri.

Veri kaynağında bulunmayan alanlar mevcut değil olarak gösterilir. Web
sitesi eksik yörünge koordinatlarını tahmin etmez veya doğrulanmamış bir
mesajın belirli bir uydudan geldiğini iddia etmez.

## Herkese açık JSON veri sözleşmesi

Web paneli `data/public/` dizinindeki UTF-8 JSON dosyalarını kullanır.

  Dosya                        Amacı
  ---------------------------- ---------------------------------------
  `station.json`               İstasyon kimliği ve durumu
  `latest.json`                Son mesajlar ve sinyal alım olayları
  `messages/index.json`        Mevcut günlük arşiv tarihleri listesi
  `messages/YYYY-MM-DD.json`   Belirli bir UTC tarihine ait mesajlar

Timestamp değerleri ISO 8601 UTC biçiminde olmalıdır. Sonunda `Z`
bulunan UTC timestamp kullanımı tercih edilir.

Günlük arşiv indeksi `available_days` dizisini kullanır. Günlük arşiv
dosyaları ve son mesaj akışı ise `messages` dizisini kullanır.

Dashboard, cache-busting query parametreleriyle JSON dosyalarını ister
ve tarayıcının önbelleğe alınmış yanıtı kullanmamasını talep eder.

### Demo verileri

Mevcut herkese açık veri dosyaları örnek kayıtlar içerir.

Demo kayıtları gerçek uydu gözlemi veya başarılı sinyal alımının kanıtı
olarak değerlendirilmemelidir. Gerçek capture ve decoding hattı çalışır
duruma geldiğinde bu kayıtlar doğrulanmış alıcı çıktılarıyla
değiştirilmelidir.

Ayrıntılar için:

``` text
data/README.md
```

dosyasına bakın.

## Testler

Proje Python'ın yerleşik `unittest` test framework'ünü kullanır.

Testleri herkese açık repository dizininden çalıştırın:

``` bash
cd /opt/ground-station/web
../.venv/bin/python -m unittest discover -s tests -v
```

Backend modüllerinde veya ortak işlevlerde değişiklik yapıldıktan sonra
testler çalıştırılmalıdır.

Testlerin başarılı olması yazılım davranışını doğrular. Bir SDR
cihazının, antenin, RF bağlantısının veya canlı uydu sinyali alım
hattının çalıştığını kanıtlamaz.

## Web panelini yerel ortamda çalıştırma

Repository dizininde Python statik HTTP sunucusunu başlatın:

``` bash
cd /opt/ground-station/web
python3 -m http.server 8000
```

Ardından şu adresi açın:

``` text
http://localhost:8000/
```

HTML sayfasını doğrudan `file://` URL'si üzerinden açmak tarayıcıların
JSON fetch isteklerini engellemesine neden olabileceğinden HTTP sunucusu
kullanılması önerilir.

## GitHub Pages ile yayınlama

Repository şu workflow dosyasını içerir:

``` text
.github/workflows/pages.yml
```

Workflow, `main` branch'ine değişiklik gönderildiğinde statik web
sitesini GitHub Pages'e yayınlar. GitHub Actions üzerinden manuel olarak
da başlatılabilir.

GitHub Pages'i yapılandırmak için:

1.  GitHub üzerinde repository'yi açın.
2.  **Settings → Pages** bölümüne gidin.
3.  **Build and deployment** altında **GitHub Actions** seçeneğini
    seçin.
4.  `main` branch'ine değişiklik gönderin veya deployment workflow'unu
    manuel çalıştırın.
5.  Repository'nin **Actions** sekmesinden workflow sonucunu kontrol
    edin.

Yayınlanan dashboard adresi:

https://tayfunmuratipek.github.io/ground-station/

Workflow repository içeriğini statik web sitesi olarak yayınlar.
Raspberry Pi backend'ini kurmaz veya çalıştırmaz.

## Veri bütünlüğü, gizlilik ve güvenlik

Yalnızca herkese açık erişime uygun verileri yayınlayın.

-   GitHub token'larını, parolaları, API secret değerlerini veya diğer
    kimlik bilgilerini tarayıcı JavaScript dosyalarına ya da herkese
    açık JSON dosyalarına koymayın.
-   Özel operasyonel yapılandırmaları yayınlamayın.
-   Ham IQ kayıtlarını herkese açık dashboard repository'sinde
    yayınlamayın.
-   Özel veya yetkisiz iletişim içeriklerini yayınlamayın.
-   Belirsiz verilerden uydu veya protokol kimliği çıkarsamayın.
-   Demo verileri, planlanmış capture oturumları ve doğrulanmış sinyal
    alım kayıtları arasındaki ayrımı koruyun.
-   Operasyonel veritabanlarını, logları, yedekleri ve ham kayıtları
    herkese açık web sitesi yerine korumalı depolamada tutun.

Herkese açık mesaj kayıtları yayınlanmadan önce doğrulanmalıdır.

## Mevcut kısıtlamalar ve geliştirme yönü

Mevcut proje çoklu uydu yer istasyonu için bir temel sağlar, ancak bazı
aşamalar hâlâ birbirinden ayrıdır.

### Uygulanmış yazılım yetenekleri

-   CelesTrak katalog indirme ve yerel önbellekleme.
-   SatNOGS yörünge verisi alternatifi.
-   Skyfield ile uydu pozisyonu hesaplama.
-   Uydu geçiş tahmini.
-   SatNOGS, AMSAT ve `gr-satellites` verileriyle radyo kataloğu işleme.
-   Dinleme görevi ve RF penceresi oluşturma.
-   Çalışma zamanı capture planlaması.
-   Dry-run capture oturumu yönetimi.
-   SQLite veri saklama ve retention işlemleri.
-   IQ depolama ve dönüştürme bileşenleri.
-   `unittest` ile otomatik testler.
-   Decoder registry, `gr_satellites` entegrasyonu, KISS ayrıştırma ve
    mesaj doğrulama bileşenleri.
-   Statik web paneli, mesaj arşivi ve mesaj detay sayfaları.
-   GitHub Pages deployment workflow'u.

### Henüz operasyonel olmayan özellikler

-   Canlı SDR donanım kontrolü.
-   Gerçek RF frekans ayarı ve IQ kaydı.
-   Canlı SDR oturumlarından otomatik kayıt segmentleri oluşturulması.
-   Canlı kayıtların decoder pipeline ile uçtan uca entegrasyonu.
-   Gerçek ortamda doğrulanmış sinyal alımı ve decode edilmiş mesaj
    yayınlama.

Bir sonraki büyük mühendislik aşaması SDR donanım adaptörünü geliştirmek
ve doğrulamak, bunu capture ve segment yaşam döngüsüne bağlamak ve
ardından kaydedilen IQ verilerini decoder pipeline ile entegre etmektir.
Donanım testleri gerçek alıcı bant genişliğini, desteklenen sample rate
değerlerini, frekans davranışını, gain ayarlarını ve kayıt
güvenilirliğini doğrulamalıdır.

Bu aşamalar tamamlanana kadar sistem; tam operasyonel bir uydu alıcısı
olarak değil, dry-run capture planlaması bulunan bir uydu takibi, geçiş
tahmini, radyo kataloğu, dinleme planlama ve dashboard platformu olarak
tanımlanmalıdır.
