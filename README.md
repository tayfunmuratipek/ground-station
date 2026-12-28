## Support the Project

Ground Station is free and open-source.
If you find this project useful and would like
to support its continued development,
consider buying me a coffee.

[![Buy Me a Coffee](https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png)](https://buymeacoffee.com/kralmurat)

# Ground Station — SDR Satellite Tracker for Raspberry Pi

**A satellite-tracking, radio-catalog, listening-planning,
IQ-processing, and telemetry-archiving platform.**

Ground Station is a Python-based application designed to build a
reliable satellite-listening workflow around orbital predictions,
transmitter metadata, Doppler calculations, RF-window planning,
persistent capture sessions, IQ recording management, and decoder
integration.

> **Current implementation status:** The application currently runs in
> **DRY RUN** mode. The real SDR hardware adapter has not been
> implemented. The runtime can plan listening sessions and capture
> segments, but it does not yet receive live RF samples from a physical
> SDR device. The IQ pipeline is hardware-independent and currently uses
> a simulated IQ source for pipeline-level testing.

------------------------------------------------------------------------

## Contents

-   [English](#english)
    -   [Current status and scope](#current-status-and-scope)
    -   [Implemented capabilities](#implemented-capabilities)
    -   [Architecture](#architecture)
    -   [Data sources](#data-sources)
    -   [Runtime configuration](#runtime-configuration)
    -   [Installation](#installation)
    -   [Running](#running)
    -   [Testing](#testing)
    -   [Data and storage](#data-and-storage)
    -   [Operational notes and
        limitations](#operational-notes-and-limitations)
-   [Türkçe](#türkçe)
    -   [Mevcut durum ve kapsam](#mevcut-durum-ve-kapsam)
    -   [Uygulanan özellikler](#uygulanan-özellikler)
    -   [Mimari](#mimari)
    -   [Veri kaynakları](#veri-kaynakları)
    -   [Yapılandırma](#yapılandırma)
    -   [Kurulum](#kurulum)
    -   [Çalıştırma](#çalıştırma)
    -   [Testler](#testler)
    -   [Veri ve depolama](#veri-ve-depolama)
    -   [Operasyonel notlar ve
        kısıtlamalar](#operasyonel-notlar-ve-kısıtlamalar)

------------------------------------------------------------------------

# English

## Current status and scope

Ground Station is an actively developed software platform. Its current
implementation focuses on the data, planning, and lifecycle-management
layers required for a satellite ground station.

The current runtime:

-   Loads station and observer-location configuration.
-   Updates satellite orbital data and predicts passes.
-   Maintains radio-transmitter catalogs.
-   Calculates transmitter-specific Doppler information when an exact
    carrier frequency is available.
-   Generates listening tasks and groups compatible tasks into RF
    windows.
-   Persists listening tasks, capture sessions, capture segments, and
    decoded messages in SQLite.
-   Runs the capture executor in dry-run mode.
-   Provides a simulated IQ source and a hardware-independent IQ/decoder
    pipeline for development and testing.
-   Integrates a `gr-satellites` decoder adapter for supported
    transmitter profiles.

**Not implemented yet:** live SDR device control and real RF
acquisition. Setting `sdr.enabled` to `true` does not enable real
capture; the current runtime explicitly keeps the capture executor in
dry-run mode.

## Implemented capabilities

### Satellite tracking and pass prediction

-   Retrieves satellite orbital data in OMM format from CelesTrak.
-   Supports multiple satellite groups and name-based searches.
-   Uses the configured observer latitude, longitude, and elevation.
-   Predicts satellite passes and stores pass information in SQLite.
-   Reconciles updated pass predictions with pending listening tasks.

### Radio-transmitter catalog

-   Imports transmitter information from SatNOGS.
-   Imports amateur-satellite frequency information from the AMSAT
    frequency dataset.
-   Reads supported `gr-satellites` YAML definitions.
-   Preserves exact-frequency, frequency-range, and incomplete
    transmitter records separately.
-   Does not invent a nominal carrier frequency when a source only
    provides a range or incomplete data.
-   Caches downloaded catalog data to reduce repeated network requests.

### Doppler tracking and RF planning

-   Calculates radial velocity and Doppler shift.
-   Uses the convention `observed frequency - transmitted frequency` for
    Doppler shift.
-   Calculates the receiver correction/tuning frequency separately.
-   Applies Doppler tracking only to transmitters with a known exact
    carrier frequency.
-   Leaves frequency ranges and incomplete frequency records untracked
    rather than guessing.
-   Plans RF windows using a configurable-in-code bandwidth assumption
    (currently 2 MHz by default).
-   Avoids scheduling duplicate work for tasks already associated with
    active capture sessions.

The 2 MHz planning bandwidth is a software planning assumption; it is
**not verified against connected SDR hardware**.

### Listening scheduler and capture lifecycle

-   Generates listening tasks from predicted passes and transmitter
    metadata.
-   Stores task state and capture-session state in SQLite.
-   Creates stable capture-session identities.
-   Plans capture segments, currently using 60-second segments by
    default.
-   Tracks session and segment lifecycle states.
-   Supports retry scheduling and retry claiming for eligible failed
    sessions.
-   Preserves existing segment plans and validates them against the
    expected plan.

### IQ storage and processing pipeline

-   Provides an IQ storage layer independent of a specific SDR device.
-   Stores IQ recordings in chunked form with metadata and SHA-256
    integrity information.
-   Checks storage capacity before accepting recordings.
-   Supports reading recordings as a stream of chunks.
-   Includes a deterministic simulated IQ source for development and
    automated tests.
-   Includes conversion from interleaved signed 8-bit IQ samples
    (`ci8_interleaved`) to signed 16-bit little-endian IQ samples
    (`int16_interleaved_le`).

The simulated source is not a substitute for an SDR hardware adapter.

### Decoder integration and message archive

-   Uses a decoder registry to describe decoder compatibility by
    protocol, modulation, data format, symbol rate, and optional
    satellite/NORAD constraints.
-   Provides a `gr-satellites` decoder adapter.
-   Converts IQ data to the format expected by the decoder and parses
    KISS output.
-   Normalizes decoded message metadata before persistence.
-   Stores decoded messages in SQLite.
-   Uses a deterministic deduplication key for outputs associated with a
    capture segment, decoder, decoder version, and output index.
-   Keeps external telemetry submission disabled.

A decoder can only produce useful results when the recording and
transmitter metadata match a supported decoder profile.

## Architecture

The main application is started by `app/main.py`.

``` text
CelesTrak OMM data
        |
        v
SatelliteTracker ---- RadioCatalog
        |                  |
        v                  v
Satellite pass data   Transmitter metadata
        |                  |
        +--------+---------+
                 |
                 v
        ListeningScheduler
                 |
                 v
          SQLite database
                 |
                 v
          RuntimePlanner
                 |
                 v
           RFWindowSelector
                 |
                 v
          CaptureExecutor
                 |
           DRY RUN only
                 |
                 v
       Capture sessions / segments

Hardware-independent processing components:

SimulatedIQSource -> IQStorage -> DecoderPipeline
                                      |
                                      v
                                DecoderRegistry
                                      |
                                      v
                                gr-satellites
                                      |
                                      v
                                KISSParser
                                      |
                                      v
                               Message archive
```

The diagram shows the implemented software components. The live runtime
currently does not connect a physical SDR to the IQ pipeline.

### Main modules

  -----------------------------------------------------------------------
  Module                              Responsibility
  ----------------------------------- -----------------------------------
  `app/main.py`                       Application startup, configuration,
                                      component wiring, and periodic
                                      runtime loop

  `app/satellite_tracker.py`          Satellite catalog updates, orbital
                                      data, and pass predictions

  `app/radio_catalog.py`              SatNOGS, AMSAT, and `gr-satellites`
                                      transmitter metadata

  `app/doppler.py`                    Doppler and radial-velocity
                                      calculations

  `app/frequency_tracker.py`          Per-transmitter Doppler tracking

  `app/listening_scheduler.py`        Listening-task generation and
                                      persistence

  `app/runtime_planner.py`            Selection of tasks in the planning
                                      horizon

  `app/rf_window_selector.py`         RF-window grouping and selection

  `app/capture_executor.py`           Capture-session lifecycle, dry-run
                                      execution, and retry coordination

  `app/capture_segment_planner.py`    Capture-segment planning

  `app/capture_segment_manager.py`    Capture-segment state management

  `app/capture_pipeline.py`           Hardware-independent IQ processing
                                      and decoder hand-off

  `app/iq_storage.py`                 IQ recording storage, metadata,
                                      chunked reads, and integrity checks

  `app/simulated_iq_source.py`        Deterministic simulated IQ samples

  `app/decoder_registry.py`           Decoder registration and
                                      compatibility selection

  `app/decoder_pipeline.py`           Decoder execution coordination and
                                      message persistence

  `app/gr_satellites_decoder.py`      `gr-satellites` process adapter and
                                      KISS output handling

  `app/message_archive.py`            Decoded-message normalization and
                                      validation

  `app/database.py`                   SQLite schema, migrations, and
                                      data-access operations

  `app/retention.py`                  Retention reporting and controlled
                                      cleanup of eligible database
                                      records
  -----------------------------------------------------------------------

## Data sources

  ------------------------------------------------------------------------------------------------------
  Source                                                             Purpose
  ------------------------------------------------------------------ -----------------------------------
  [CelesTrak](https://celestrak.org/)                                Satellite orbital elements and
                                                                     satellite-group data

  [SatNOGS DB](https://db.satnogs.org/)                              Satellite transmitter metadata

  [AMSAT frequency                                                   Amateur-satellite frequency
  dataset](https://github.com/palewire/amateur-satellite-database)   information

  `gr-satellites` YAML definitions                                   Decoder/profile metadata
  ------------------------------------------------------------------------------------------------------

Network access is required for catalog refreshes. Cached data may be
used when available.

## Runtime configuration

The runtime expects:

``` text
/opt/ground-station/config/station.json
```

The configuration file is deployment-specific and should not be
committed if it contains private station information.

Example structure:

``` json
{
  "station": {
    "name": "My Ground Station",
    "version": "0.1.0",
    "hostname": "groundstation"
  },
  "location": {
    "latitude": 0.0,
    "longitude": 0.0,
    "elevation_m": 0.0
  },
  "logging": {
    "directory": "/var/log/ground-station",
    "level": "INFO"
  },
  "storage": {
    "database_dir": "/var/lib/ground-station/database",
    "archive_dir": "/var/lib/ground-station/archive",
    "raw_dir": "/var/lib/ground-station/raw",
    "decoded": "/var/lib/ground-station/decoded"
  },
  "sdr": {
    "enabled": false
  }
}
```

All values under `storage` are treated as directories and are created
during startup.

The satellite cache is stored under:

``` text
/var/lib/ground-station/satellites
```

The database file is:

``` text
<storage.database_dir>/groundstation.db
```

The listening schedule export is:

``` text
<storage.archive_dir>/listening_schedule.json
```

## Installation

The production deployment currently targets a Raspberry Pi running
Debian-based Linux. The source uses Python 3.10 or newer language
features; the current Raspberry Pi environment has been tested with
Python 3.13.

Install the Python dependencies in a virtual environment:

``` bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install requests skyfield PyYAML
```

The `gr-satellites` decoder additionally requires a working
`gr_satellites` executable and its GNU Radio/runtime dependencies.
Install those using the instructions for the target operating system and
verify that the executable is available at the path configured by the
decoder adapter (currently `/usr/bin/gr_satellites` by default).

There is no dependency lockfile included in this source snapshot. For
reproducible deployments, pin and maintain dependency versions in the
deployment environment.

## Running

From the project directory:

``` bash
.venv/bin/python -m app.main
```

The application expects the configuration file at
`/opt/ground-station/config/station.json` in the current deployment
layout.

The current runtime loop periodically performs:

-   Satellite catalog refreshes.
-   Satellite pass prediction.
-   Listening-schedule generation.
-   Capture-executor checks.
-   Retention reporting and cleanup of eligible database records.

The receiver defaults to dry-run. Live RTL-SDR Blog V4L capture requires
`sdr.enabled` set to `true`, `sdr.capture_mode` set to `live`, and the
configured `rtl_sdr` executable available to the service account.

## Testing

The project uses Python's built-in `unittest` framework.

Run the full test suite from the project root:

``` bash
.venv/bin/python -m unittest discover -s tests -v
```

Run an individual test module:

``` bash
.venv/bin/python -m unittest tests.test_decoder_pipeline -v
```

Tests cover database operations and migrations, satellite tracking and
pass reconciliation, radio-catalog handling, Doppler calculations,
scheduling, RF-window selection, capture lifecycle and retries, IQ
storage, decoder integration, and message archival.

The latest full-suite result for the active Raspberry Pi working tree at
the time this README was prepared was **386 tests passing**. Test counts
may change as the project evolves.

## Data and storage

The main SQLite database stores:

-   Satellite passes.
-   Radio-frequency/transmitter catalog records.
-   Listening tasks.
-   Capture sessions.
-   Capture segments.
-   Decoded messages.

IQ recordings are stored separately from SQLite. Recording metadata
includes the satellite/transmitter context, frequency and sample-rate
information, sample format, timestamps, and integrity information.

The retention component currently defines:

-   Listening-task retention: 7 days.
-   Satellite-pass retention: 7 days.
-   Capture-record retention: 30 days, subject to safety checks.

Retention is deliberately conservative:

-   Decoded messages are not automatically deleted.
-   Radio-frequency catalog records are not automatically deleted.
-   IQ files are not automatically deleted.
-   Capture records associated with stored IQ files or archived messages
    are protected by cleanup conditions.

Keep independent backups of the SQLite database and IQ recording
directories. A database backup alone does not include raw IQ files.

## Operational notes and limitations

1.  **Live SDR capture requires explicit activation.** The RTL-SDR Blog
    V4L path is exercised with a test executable. Physical acceptance is pending.
2.  **Runtime dry-run behavior.** The default service plans and tracks
    capture lifecycle state without receiving live RF samples.
3.  **Capture source.** `CapturePipeline` defaults to simulated IQ for
    direct calls. The live service injects the RTL-SDR adapter and queues
    decode work for the decoder worker.
4.  **Planning bandwidth.** The 2 MHz RF-window bandwidth is a planning
    assumption and has not been verified against physical hardware.
5.  **Decoder prerequisites.** The `gr-satellites` executable and
    compatible profiles must be installed for real decoder execution.
6.  **Configuration privacy.** Keep station-specific configuration,
    database files, IQ recordings, credentials, and backups out of the
    public repository.
7.  **Hardware validation remains.** Frequency limits, sample rates,
    gain behavior, bandwidth, and receiver tuning must be validated with
    the actual SDR hardware before operational use.

------------------------------------------------------------------------

# Türkçe

## Mevcut durum ve kapsam

Ground Station; uydu geçişlerini, radyo verici kataloglarını, Doppler
hesaplamalarını, dinleme planlamasını, yakalama oturumlarını, IQ kayıt
yönetimini ve telemetri çözümleme altyapısını bir araya getirmek için
geliştirilen Python tabanlı bir yer istasyonu yazılımıdır.

Mevcut geliştirme aşaması öncelikle veri, planlama ve yaşam döngüsü
yönetimi katmanlarına odaklanır.

Uygulamanın mevcut çalışma biçimi:

-   Yer istasyonu ve gözlem noktası yapılandırmasını yükler.
-   Uydu yörünge verilerini günceller ve geçiş tahminleri üretir.
-   Radyo verici kataloglarını yönetir.
-   Kesin taşıyıcı frekansı bilinen vericiler için Doppler bilgisi
    hesaplar.
-   Dinleme görevleri oluşturur ve uyumlu görevleri RF pencerelerinde
    gruplar.
-   Dinleme görevlerini, yakalama oturumlarını, segmentleri ve
    çözümlenmiş mesajları SQLite üzerinde saklar.
-   Yakalama yürütücüsünü `DRY RUN` modunda çalıştırır.
-   Geliştirme ve test amacıyla simüle IQ kaynağı ve donanımdan bağımsız
    IQ/decoder hattı sağlar.
-   Desteklenen verici profilleri için `gr-satellites` decoder adaptörü
    içerir.

**Henüz uygulanmayan özellik:** Fiziksel SDR cihazının kontrol edilmesi
ve gerçek RF sinyalinin donanımdan alınması. `sdr.enabled` değerini
`true` yapmak gerçek yakalamayı etkinleştirmez; mevcut ana uygulama
yakalama yürütücüsünü açıkça dry-run modunda başlatır.

## Uygulanan özellikler

### Uydu takibi ve geçiş tahmini

-   CelesTrak üzerinden OMM formatında uydu yörünge verisi alır.
-   Birden fazla uydu grubunu ve isim tabanlı aramaları destekler.
-   Yapılandırılmış enlem, boylam ve rakım değerlerini gözlem noktası
    olarak kullanır.
-   Uydu geçişlerini tahmin eder ve SQLite veritabanına kaydeder.
-   Güncellenen geçiş tahminlerini bekleyen dinleme görevleriyle
    uzlaştırır.

### Radyo verici kataloğu

-   SatNOGS üzerinden verici bilgilerini alır.
-   AMSAT frekans veri setinden amatör uydu frekanslarını alır.
-   Desteklenen `gr-satellites` YAML tanımlarını okur.
-   Kesin frekans, frekans aralığı ve eksik frekans bilgisi olan
    kayıtları ayrı şekilde korur.
-   Kaynak yalnızca frekans aralığı veya eksik bilgi veriyorsa tahmini
    bir taşıyıcı frekans uydurmaz.
-   Tekrarlanan ağ isteklerini azaltmak için indirilen katalog
    verilerini önbelleğe alır.

### Doppler takibi ve RF planlama

-   Radyal hız ve Doppler kayması hesaplar.
-   Doppler kayması için `gözlenen frekans - gönderilen frekans` işaret
    kuralını kullanır.
-   Alıcının ayarlanması gereken düzeltme/tuning frekansını ayrıca
    hesaplar.
-   Doppler takibini yalnızca kesin taşıyıcı frekansı bilinen vericilere
    uygular.
-   Frekans aralığı veya eksik frekans bilgisi olan kayıtlar için tahmin
    yürütmez.
-   Varsayılan olarak kod içinde tanımlanmış 2 MHz bant genişliği
    varsayımıyla RF pencereleri planlar.
-   Aktif yakalama oturumlarıyla zaten ilişkilendirilmiş görevlerin
    tekrar planlanmasını önler.

2 MHz bant genişliği yazılımsal bir planlama varsayımıdır; bağlı SDR
donanımında doğrulanmış değildir.

### Dinleme zamanlayıcısı ve yakalama yaşam döngüsü

-   Uydu geçişleri ve verici bilgilerine göre dinleme görevleri üretir.
-   Görev ve yakalama oturumu durumlarını SQLite üzerinde saklar.
-   Kararlı yakalama oturumu kimlikleri oluşturur.
-   Varsayılan olarak 60 saniyelik yakalama segmentleri planlar.
-   Oturum ve segment yaşam döngüsü durumlarını takip eder.
-   Uygun başarısız oturumlar için yeniden deneme planlamasını
    destekler.
-   Mevcut segment planlarını korur ve beklenen planla uyumunu doğrular.

### IQ depolama ve işleme hattı

-   Belirli bir SDR cihazına bağımlı olmayan IQ depolama katmanı sağlar.
-   IQ kayıtlarını parçalara bölerek metadata ve SHA-256 bütünlük
    bilgisiyle saklar.
-   Kayıt kabul etmeden önce depolama kapasitesini kontrol eder.
-   Kayıtları parça akışı şeklinde okumayı destekler.
-   Geliştirme ve otomatik testler için deterministik simüle IQ kaynağı
    içerir.
-   İşaretli 8-bit iç içe IQ örneklerini (`ci8_interleaved`), işaretli
    16-bit little-endian IQ örneklerine (`int16_interleaved_le`)
    dönüştürür.

Simüle IQ kaynağı, gerçek SDR donanım adaptörünün yerine geçmez.

### Decoder entegrasyonu ve mesaj arşivi

-   Decoder uyumluluğunu protokol, modülasyon, veri formatı, sembol hızı
    ve isteğe bağlı uydu/NORAD kısıtlarına göre tanımlayan bir kayıt
    sistemi kullanır.
-   `gr-satellites` decoder adaptörü sağlar.
-   IQ verisini decoder'ın beklediği formata dönüştürür ve KISS
    çıktısını ayrıştırır.
-   Çözümlenen mesaj metadata alanlarını doğrular ve standartlaştırır.
-   Çözümlenen mesajları SQLite üzerinde saklar.
-   Yakalama segmenti, decoder, decoder sürümü ve çıktı sırasına bağlı
    deterministik bir tekilleştirme anahtarı kullanır.
-   Harici telemetri gönderimini devre dışı tutar.

Decoder'ın anlamlı sonuç üretebilmesi için kayıt verisinin ve verici
metadata bilgilerinin desteklenen decoder profiliyle eşleşmesi gerekir.

## Mimari

Ana uygulama `app/main.py` dosyasından başlatılır.

``` text
CelesTrak OMM verisi
        |
        v
SatelliteTracker ---- RadioCatalog
        |                  |
        v                  v
Uydu geçiş verisi     Verici metadata
        |                  |
        +--------+---------+
                 |
                 v
        ListeningScheduler
                 |
                 v
          SQLite veritabanı
                 |
                 v
          RuntimePlanner
                 |
                 v
           RFWindowSelector
                 |
                 v
          CaptureExecutor
                 |
             DRY RUN
                 |
                 v
       Yakalama oturumları / segmentler

Donanımdan bağımsız işleme bileşenleri:

SimulatedIQSource -> IQStorage -> DecoderPipeline
                                      |
                                      v
                                DecoderRegistry
                                      |
                                      v
                                gr-satellites
                                      |
                                      v
                                  KISSParser
                                      |
                                      v
                                Mesaj arşivi
```

Şema yazılım bileşenlerini gösterir. Mevcut canlı çalışma döngüsü
fiziksel bir SDR cihazını IQ işleme hattına bağlamaz.

### Ana modüller

  -----------------------------------------------------------------------
  Modül                               Sorumluluk
  ----------------------------------- -----------------------------------
  `app/main.py`                       Uygulama başlangıcı, yapılandırma,
                                      bileşenlerin bağlanması ve
                                      periyodik çalışma döngüsü

  `app/satellite_tracker.py`          Uydu kataloğu güncelleme, yörünge
                                      verileri ve geçiş tahminleri

  `app/radio_catalog.py`              SatNOGS, AMSAT ve `gr-satellites`
                                      verici metadata bilgileri

  `app/doppler.py`                    Doppler ve radyal hız hesaplamaları

  `app/frequency_tracker.py`          Verici bazında Doppler takibi

  `app/listening_scheduler.py`        Dinleme görevlerinin oluşturulması
                                      ve saklanması

  `app/runtime_planner.py`            Planlama zaman aralığındaki
                                      görevlerin seçilmesi

  `app/rf_window_selector.py`         RF pencerelerinin gruplanması ve
                                      seçilmesi

  `app/capture_executor.py`           Yakalama oturumu yaşam döngüsü,
                                      dry-run yürütme ve yeniden deneme
                                      koordinasyonu

  `app/capture_segment_planner.py`    Yakalama segmentlerinin planlanması

  `app/capture_segment_manager.py`    Yakalama segmenti durum yönetimi

  `app/capture_pipeline.py`           Donanımdan bağımsız IQ işleme ve
                                      decoder aktarımı

  `app/iq_storage.py`                 IQ kayıtlarının saklanması,
                                      metadata, parçalı okuma ve bütünlük
                                      kontrolleri

  `app/simulated_iq_source.py`        Deterministik simüle IQ örnekleri

  `app/decoder_registry.py`           Decoder kaydı ve uyumluluk seçimi

  `app/decoder_pipeline.py`           Decoder yürütme koordinasyonu ve
                                      mesajların saklanması

  `app/gr_satellites_decoder.py`      `gr-satellites` süreç adaptörü ve
                                      KISS çıktısının işlenmesi

  `app/message_archive.py`            Çözümlenmiş mesajların
                                      standartlaştırılması ve
                                      doğrulanması

  `app/database.py`                   SQLite şeması, migration işlemleri
                                      ve veri erişim fonksiyonları

  `app/retention.py`                  Saklama süresi raporlaması ve uygun
                                      veritabanı kayıtlarının kontrollü
                                      temizliği
  -----------------------------------------------------------------------

## Veri kaynakları

  ---------------------------------------------------------------------------------------------------
  Kaynak                                                          Kullanım
  --------------------------------------------------------------- -----------------------------------
  [CelesTrak](https://celestrak.org/)                             Uydu yörünge elemanları ve uydu
                                                                  grubu verileri

  [SatNOGS DB](https://db.satnogs.org/)                           Uydu verici metadata bilgileri

  [AMSAT frekans veri                                             Amatör uydu frekans bilgileri
  seti](https://github.com/palewire/amateur-satellite-database)   

  `gr-satellites` YAML tanımları                                  Decoder ve profil metadata
                                                                  bilgileri
  ---------------------------------------------------------------------------------------------------

Katalogların güncellenmesi için ağ erişimi gerekir. Kullanılabilir
önbellek varsa ağ erişimi başarısız olduğunda önceki önbellek
kullanılabilir.

## Yapılandırma

Uygulama mevcut dağıtım düzeninde şu dosyayı bekler:

``` text
/opt/ground-station/config/station.json
```

Bu dosya kuruluma/istasyona özeldir. İstasyon konumunu veya özel
bilgileri içeriyorsa public repoya eklenmemelidir.

Örnek yapı:

``` json
{
  "station": {
    "name": "My Ground Station",
    "version": "0.1.0",
    "hostname": "groundstation"
  },
  "location": {
    "latitude": 0.0,
    "longitude": 0.0,
    "elevation_m": 0.0
  },
  "logging": {
    "directory": "/var/log/ground-station",
    "level": "INFO"
  },
  "storage": {
    "database_dir": "/var/lib/ground-station/database",
    "archive_dir": "/var/lib/ground-station/archive",
    "raw_dir": "/var/lib/ground-station/raw",
    "decoded": "/var/lib/ground-station/decoded"
  },
  "sdr": {
    "enabled": false
  }
}
```

`storage` altındaki tüm değerler dizin olarak değerlendirilir ve
uygulama başlangıcında oluşturulur.

Uydu önbelleği:

``` text
/var/lib/ground-station/satellites
```

SQLite veritabanı:

``` text
<storage.database_dir>/groundstation.db
```

Dinleme programı dışa aktarımı:

``` text
<storage.archive_dir>/listening_schedule.json
```

## Kurulum

Mevcut üretim dağıtımı Debian tabanlı Linux üzerinde çalışan Raspberry
Pi'yi hedefler. Kaynak kod Python 3.10 ve üzerindeki dil özelliklerini
kullanır; mevcut Raspberry Pi ortamı Python 3.13 ile test edilmiştir.

Python bağımlılıklarını sanal ortamda kur:

``` bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install requests skyfield PyYAML
```

`gr-satellites` decoder için ayrıca çalışan bir `gr_satellites`
yürütülebilir dosyası ve GNU Radio/çalışma zamanı bağımlılıkları
gerekir. Bunları hedef işletim sistemine uygun `gr-satellites` kurulum
yönergeleriyle yükle. Decoder adaptörünün varsayılan olarak kullandığı
yürütülebilir dosya yolu şu anda `/usr/bin/gr_satellites` şeklindedir.

Bu kaynak anlık görüntüsünde bağımlılıkları sabitleyen bir lockfile
bulunmamaktadır. Tekrarlanabilir dağıtımlar için bağımlılık sürümlerini
dağıtım ortamında sabitleyip yönet.

## Çalıştırma

Proje dizininden:

``` bash
.venv/bin/python -m app.main
```

Mevcut dağıtım düzeninde yapılandırma dosyası
`/opt/ground-station/config/station.json` konumunda olmalıdır.

Uygulamanın periyodik çalışma döngüsü şunları gerçekleştirir:

-   Uydu kataloğunu güncelleme.
-   Uydu geçişlerini tahmin etme.
-   Dinleme programı oluşturma.
-   Yakalama yürütücüsünü kontrol etme.
-   Saklama politikası raporlaması ve uygun veritabanı kayıtlarını
    temizleme.

Varsayılan servis modu dry-run'dır. RTL-SDR Blog V4L ile canlı alım için
`sdr.enabled` değeri `true`, `sdr.capture_mode` değeri `live` olmalı ve
`rtl_sdr` yürütülebilir dosyası servis hesabından kullanılabilmelidir.

## Testler

Proje Python'ın yerleşik `unittest` test altyapısını kullanır.

Tüm testleri proje kök dizininden çalıştır:

``` bash
.venv/bin/python -m unittest discover -s tests -v
```

Tek bir test modülünü çalıştır:

``` bash
.venv/bin/python -m unittest tests.test_decoder_pipeline -v
```

Testler; veritabanı işlemleri ve migration'lar, uydu takibi ve geçiş
uzlaştırma, radyo kataloğu, Doppler hesaplamaları, zamanlama, RF
penceresi seçimi, yakalama yaşam döngüsü ve yeniden denemeler, IQ
depolama, decoder entegrasyonu ve mesaj arşivleme alanlarını kapsar.

Bu README hazırlanırken aktif Raspberry Pi çalışma ağacında son tam test
sonucu **386 başarılı testtir**. Proje geliştikçe test sayısı
değişebilir.

## Veri ve depolama

Ana SQLite veritabanı şu verileri saklar:

-   Uydu geçişleri.
-   Radyo frekansı/verici katalog kayıtları.
-   Dinleme görevleri.
-   Yakalama oturumları.
-   Yakalama segmentleri.
-   Çözümlenmiş mesajlar.

IQ kayıtları SQLite dışında saklanır. Kayıt metadata bilgileri
uydu/verici bağlamını, frekans ve örnekleme hızı bilgilerini, örnek
formatını, zaman damgalarını ve bütünlük bilgilerini içerir.

Retention bileşeninde tanımlı süreler:

-   Dinleme görevleri: 7 gün.
-   Uydu geçişleri: 7 gün.
-   Yakalama kayıtları: 30 gün; güvenlik kontrollerine bağlıdır.

Veri kaybını önlemek için retention davranışı temkinlidir:

-   Çözümlenmiş mesajlar otomatik silinmez.
-   Radyo frekansı katalog kayıtları otomatik silinmez.
-   IQ dosyaları otomatik silinmez.
-   IQ dosyası veya arşivlenmiş mesajlarla ilişkili yakalama kayıtları
    temizleme koşulları tarafından korunur.

SQLite veritabanının ve IQ kayıt dizinlerinin bağımsız yedeklerini tut.
Yalnızca veritabanının yedeğini almak ham IQ dosyalarını kapsamaz.

## Operasyonel notlar ve kısıtlamalar

1.  **Canlı SDR alımı açıkça etkinleştirilir.** RTL-SDR Blog V4L yolu test
    yürütülebiliriyle sınanmıştır. Fiziksel cihaz kabulü beklemektedir.
2.  **Varsayılan çalışma modu dry-run'dır.** Servis canlı RF örneği
    almadan yakalama oturumlarını planlar ve izler.
3.  **IQ kaynağı.** Doğrudan `CapturePipeline` çağrıları varsayılan olarak
    simülasyon kullanır. Canlı servis RTL-SDR adaptörünü kullanır ve decode
    işlerini decoder kuyruğuna ekler.
4.  **Planlama bant genişliği.** 2 MHz RF pencere bant genişliği
    varsayımı fiziksel donanımda doğrulanmamıştır.
5.  **Decoder ön koşulları.** Gerçek decoder çalıştırmak için
    `gr-satellites` yürütülebilir dosyası ve uyumlu profiller kurulu
    olmalıdır.
6.  **Yapılandırma gizliliği.** İstasyona özel yapılandırma, veritabanı
    dosyaları, IQ kayıtları, kimlik bilgileri ve yedekler public repoya
    eklenmemelidir.
7.  **Donanım doğrulaması gereklidir.** Frekans sınırları, örnekleme
    hızları, kazanç davranışı, bant genişliği ve alıcı tuning ayarları
    operasyonel kullanımdan önce gerçek SDR donanımıyla doğrulanmalıdır.

------------------------------------------------------------------------

## Projeyi Destekle

Ground Station ücretsiz ve açık kaynaklı bir projedir. Bu projeyi faydalı buluyor ve geliştirilmesine destek olmak istiyorsanız, bana bir kahve ısmarlayabilirsiniz.

[![Buy Me a Coffee](https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png)](https://buymeacoffee.com/kralmurat)

## Optional Pi publisher

The receiver and publisher run independently. The publisher queues decoded
reception metadata in SQLite and adds immutable pages of up to 50 records per
UTC day and batch. It keeps existing archive links and files. Automated exports
omit message text, raw payloads, local paths and attachments. Use the reviewed
snapshot exporter for media and payloads.

Set up a dedicated bare clone under the Pi operator's home directory. Give
the operator's Git identity and SSH credentials permission to push the target
repository. The publisher checks out fetched `main` in a temporary worktree and
uses a normal fast-forward push. It does not stage changes from the station
checkout.

```bash
clear
git clone --bare git@github.com:tayfunmuratipek/ground-station.git "$HOME/ground-station-publish.git"
```

From the station checkout, `status` shows pending and confirmed records and the
last retry error. Approve an existing decoded record with `enqueue ID` after
reviewing its public metadata. The first run with `--auto-new` records the current
message ID as a cutoff so pre-existing records require explicit approval.
Subsequent runs with that option queue decoded records above that cutoff.

```bash
clear
cd /opt/ground-station &&
.venv/bin/python -m app.public_publish \
  --db /var/lib/ground-station/database/groundstation.db status
```

Run the following command only when new decoded metadata may be published.
To deliver only explicitly queued IDs, omit `--auto-new`. Run the same command
as a separate systemd service for unattended operation after validating the
operator account, Git identity, storage access, and Pages destination. Without
`--watch` the publisher performs a single cycle and exits.

```bash
clear
cd /opt/ground-station &&
.venv/bin/python -m app.public_publish \
  --db /var/lib/ground-station/database/groundstation.db run \
  --git-cache "$HOME/ground-station-publish.git" \
  --pages-url https://tayfunmuratipek.github.io/ground-station/ \
  --auto-new --watch
```

A successful push is followed by a public Pages readback of the batch receipt,
archive index and referenced pages. Each page must match its SHA-256 and
include the queued public metadata. Git failures get a persisted retry delay.
A pending Pages deployment is checked again after 60 seconds. The publisher
does not delete local records or IQ files.

## Local storage and database backups

The Pi service accepts a `storage_limits` object in its local station JSON.
See `config.example.json` for byte limits and optional mount settings. Set
`storage.decoder_scratch_dir` to a dedicated directory for decoder work.
Completed temporary jobs remove their work directories. An interrupted job's
leftover files count toward the scratch budget.

When moving IQ or decoder scratch to a dedicated Linux filesystem, set the
corresponding `raw_mount` or `scratch_mount` and the matching UUID. The
configured directory must be under that mounted volume. IQ writes serialize
across cooperating recorders and check free space while capturing. Decoder
work stages only the converted IQ and checks the KISS output size before
reading it. This is a staging budget, not a filesystem quota on the child
process. The optional SQLite limit applies to the station database connections
opened by the receiver and to the main database pages. The retention report
logs SQLite journal and WAL sizes separately.

Retention can remove old, explicitly marked dry-run segments with no IQ
links, prior IQ attempts, messages or decode jobs. It keeps payloads and IQ
files. A Pages receipt confirms a metadata publication and does not
acknowledge a raw recording backup.

To create a consistent SQLite snapshot, run the backup command with a new
destination. For a USB backup, set the mount and UUID to the values of the
actual device. The command checks the available space, uses SQLite's backup
API, checks the resulting database and prints its SHA-256. Test restoring into
a separate directory before using a backup for recovery.

```bash
clear
cd /opt/ground-station &&
.venv/bin/python -m app.database_backup \
  --db /var/lib/ground-station/database/groundstation.db \
  --output "$HOME/groundstation-$(date -u +%Y%m%dT%H%M%SZ).db"
```
