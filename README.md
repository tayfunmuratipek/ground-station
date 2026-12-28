# Ground Station

**An open-source Raspberry Pi ground station for scheduled satellite reception, IQ recording, decoding, and a public reception archive.**

[Live dashboard](https://tayfunmuratipek.github.io/ground-station/) · [Live operations](https://tayfunmuratipek.github.io/ground-station/live.html) · [Message archive](https://tayfunmuratipek.github.io/ground-station/archive.html) · [Satellites heard](https://tayfunmuratipek.github.io/ground-station/satellites.html)

[English](#english) · [Türkçe](#türkçe)

## English

### Current status

The deployed station uses a Raspberry Pi 4 and an RTL-SDR Blog V4L for **live RF capture**. It predicts passes, selects a receiver frequency, records signed 8-bit IQ, dispatches matching decoders, stores results in SQLite, and publishes eligible messages and media to GitHub Pages. The public website also shows a rolling operations journal and upcoming listening plans.

The repository's `config.example.json` starts in **dry-run** mode so a new installation cannot assume that SDR hardware is connected. Live capture requires `sdr.enabled: true`, `sdr.capture_mode: "live"`, a working `rtl_sdr` executable, and a station-specific configuration. The live receiver defaults to **1,024,000 samples/s** unless configured otherwise. This sample rate is used by both capture and RF-window planning.

A recorded IQ file or a decoder result does not by itself prove a satellite transmission. Public products carry verification and provenance information; unverified packets and Morse readings are labelled accordingly. Many scheduled passes produce no accepted frame or usable image.

### Reception workflow

```text
Orbital elements + transmitter catalogs + station location
                         ↓
              Pass and RF-window planner
                         ↓
          RTL-SDR capture → IQ + metadata + SHA-256
                         ↓
          Decoder selection → queued decoder jobs
                         ↓
       Frame, telemetry, text, audio, or image review
                         ↓
            SQLite → publisher → GitHub Pages
```

- Orbital predictions use CelesTrak OMM data. Transmitter profiles come from SatNOGS, AMSAT data, `gr-satellites` definitions, and the project's reviewed profiles.
- The planner considers Doppler, configured bandwidth, decoder compatibility, and receiver contention. When science-first scheduling is enabled, METEOR LRPT has the highest reception priority. A candidate is a prediction, not a confirmed transmission.
- IQ recordings include capture context and integrity metadata. A five-second no-samples check can trigger one configured USB power recovery attempt. Capture, decode, recovery, and publication have separate persistent states.
- The decoder registry selects by satellite, frequency, modulation, protocol, symbol rate, and profile availability. Unsupported or unmatched channels are reported rather than silently treated as decoded.
- Finished IQ is reclaimed only after decoder and publication safety checks. Protected science and METEOR recordings normally receive a 24-hour review window. When free space drops below 30 GiB, the low-space path attempts to reclaim about 5 GiB of the oldest eligible IQ; pending work and unsafe records remain protected.

### Decoders and products

| Path | Intended output | Requirement or limitation |
| --- | --- | --- |
| `gr-satellites` and satellite profiles | KISS frames and supported telemetry | Requires a matching profile and decodable RF |
| ORBCOMM | Verified ephemeris reports and RF identity | Position reports are technical telemetry |
| SatDump and METEOR recovery | LRPT CADU, MSU-MR images and partial strips | Missing CADU or scan lines can leave incomplete images |
| LoRa | CRC-checked frames and supported payload fields | A valid LoRa frame may still lack an interpreted payload |
| CW, including DeepCW and fallback decoding | Morse text and supported beacons | Candidate text may be unverified |
| Dire Wolf / multimon-ng | Compatible AX.25/APRS paths | Optional external programs; profile dependent |
| SSTV / SSDV | Images from supported broadcasts | Mode, packet integrity, and enough signal are required |
| SatNOGS/Kaitai and local parsers | Supported spacecraft measurements | A parser must match the actual spacecraft frame |

Standalone FM/SSB audio review is controlled by `sdr.audio_review_enabled` and is **off** in the example configuration. Decoder-produced media is handled separately. External programs and optional Python packages are needed for some rows; registering a decoder does not mean every transmitter using that modulation is understood.

### Public site and publication

- The [dashboard](https://tayfunmuratipek.github.io/ground-station/) shows receiver status, highlights, statistics, and the number of distinct satellite identifiers heard.
- [Satellites heard](https://tayfunmuratipek.github.io/ground-station/satellites.html) lists those identifiers alphabetically. Each satellite has a reception page with its archived passes and messages.
- The [archive](https://tayfunmuratipek.github.io/ground-station/archive.html) groups messages by pass; [message details](https://tayfunmuratipek.github.io/ground-station/message.html) show approved payloads, telemetry, media, RF information, and a predicted pass path when available.
- [Live operations](https://tayfunmuratipek.github.io/ground-station/live.html) shows recent activity, decoder work, errors, current capture, and planned passes.
- `app/public_publish.py` runs independently of the receiver. It queues eligible records, writes immutable public pages, pushes through an isolated Git checkout, and waits for a GitHub Pages readback before marking a batch confirmed. The journal and receiver status have their own refresh path.

Publication rules deliberately exclude unsupported content and some decoded packets without an approved public summary. `IQ integrity: Verified` describes the recording file, not the scientific validity of an image or measurement.

### Setup and operation

The active Pi layout uses `/opt/ground-station` for code, `/opt/ground-station/config/station.json` for private configuration, and `/var/lib/ground-station` for SQLite, IQ, and decoder data. See [config.example.json](config.example.json) for the full storage and SDR settings. Keep the local configuration, database, recordings, credentials, and backups out of Git.

On a compatible Debian/Raspberry Pi OS system:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp config.example.json config/station.json
.venv/bin/python -m app.main
```

Edit `config/station.json` for the real station location, storage paths, and SDR settings before running. For live capture, set `sdr.enabled` to `true`, `sdr.capture_mode` to `live`, and provide the installed `rtl_sdr` executable. Optional radio packages are listed in [requirements-radio.txt](requirements-radio.txt) and [requirements-deepcw.txt](requirements-deepcw.txt); external decoder setup is documented in [scripts/decoder_dependencies.sh](scripts/decoder_dependencies.sh). The example configuration is a starting point, not the deployed Pi configuration.

The Pi deployment runs the receiver and publisher as separate systemd services. Useful checks on that machine are:

```bash
systemctl status ground-station.service
systemctl status ground-station-publisher@kralmurat.service
.venv/bin/python -m app.public_publish --db /var/lib/ground-station/database/groundstation.db status
```

For a consistent SQLite backup, use `python -m app.database_backup --db PATH --output PATH`. A database backup does **not** contain the IQ files.

### Tests and limits

```bash
.venv/bin/python -m unittest discover -s tests -t .
.venv/bin/python -m app.validate_public_archive web/data/public
```

The test suite includes capture, storage, recovery, decoder selection, publication, and web-data checks. Real RF success also depends on antenna geometry, signal strength, interference, frequency accuracy, power and USB stability, current orbital elements, and a correct decoder profile. METEOR imagery can be partial even when CADU blocks are verified. Science catalog entries describe targets and parser support; they are not a guarantee of valid measurements on every pass.

## Türkçe

### Güncel durum

Canlı istasyonda **Raspberry Pi 4** ve **RTL-SDR Blog V4L** ile gerçek RF kaydı yapılıyor. Yazılım uydu geçişlerini tahmin ediyor, alıcı frekansını seçiyor, 8 bit işaretli IQ kaydediyor, uygun decoder işlerini açıyor, sonuçları SQLite'ta tutuyor ve yayınlanabilir mesajlarla medyayı GitHub Pages'e gönderiyor. Web sitesinde geçmiş kayıtlar, canlı işlem günlüğü ve yaklaşan dinleme planları bulunuyor.

Depodaki `config.example.json` güvenli başlangıç için **dry-run** modundadır. Canlı kayıt için `sdr.enabled: true`, `sdr.capture_mode: "live"`, çalışan bir `rtl_sdr` programı ve istasyona özel yapılandırma gerekir. Canlı alıcının varsayılan örnekleme hızı, farklı bir değer verilmediyse **1.024.000 örnek/s**'dir. Kayıt ve RF pencere planı aynı hızı kullanır.

IQ dosyası veya decoder çıktısı tek başına gerçek uydu yayını kanıtlamaz. Yayınlanan ürünlerde doğrulama ve kaynak bilgisi bulunur; doğrulanmamış paketler ve Mors okumaları açıkça işaretlenir. Planlanan birçok geçişten geçerli çerçeve veya kullanılabilir görüntü çıkmayabilir.

### Alım akışı

```text
Yörünge verisi + verici kataloğu + istasyon konumu
                       ↓
             Geçiş ve RF pencere planı
                       ↓
       RTL-SDR kaydı → IQ + metadata + SHA-256
                       ↓
       Decoder seçimi → kalıcı decoder kuyruğu
                       ↓
      Çerçeve, telemetri, metin ve medya incelemesi
                       ↓
           SQLite → publisher → GitHub Pages
```

- Yörünge tahminleri CelesTrak OMM verisini kullanır. Verici profilleri SatNOGS, AMSAT, `gr-satellites` ve projedeki incelenmiş tanımlardan gelir.
- Planlayıcı Doppler'i, yapılandırılmış bant genişliğini, decoder uyumunu ve tek alıcının çakışan görevlerini hesaba katar. Bilimsel önceliklendirme etkinse METEOR LRPT en yüksek alım önceliğine sahiptir. Aday geçiş, doğrulanmış yayın anlamına gelmez.
- IQ kayıtlarına alım bağlamı ve bütünlük bilgisi eklenir. İlk beş saniyede örnek gelmezse, yapılandırılmış USB güç kurtarması bir kez denenebilir. Kayıt, decode, kurtarma ve yayın aşamaları ayrı durumlarda tutulur.
- Decoder kaydı uydu, frekans, modülasyon, protokol, sembol hızı ve uygun profil üzerinden seçim yapar. Desteklenmeyen kanallar başarılı decode gibi gösterilmez.
- İşi biten IQ, decoder ve yayın güvenlik kontrollerinden sonra temizlenir. Korunan bilimsel ve METEOR kayıtlarına normalde 24 saatlik inceleme süresi verilir. Boş alan 30 GiB altına düşerse, düşük alan temizliği uygun en eski IQ'lardan yaklaşık 5 GiB açmayı dener; bekleyen işler ve güvensiz kayıtlar korunur.

### Decoder'lar ve çıktılar

| Yol | Hedeflenen çıktı | Gereklilik veya sınır |
| --- | --- | --- |
| `gr-satellites` ve uydu profilleri | KISS çerçeveleri ve desteklenen telemetri | Uygun profil ve çözülebilir RF gerekir |
| ORBCOMM | Doğrulanmış yörünge/konum raporları ve RF kimliği | Konum raporları teknik telemetridir |
| SatDump ve METEOR kurtarma | LRPT CADU, MSU-MR görüntüleri ve kısmi şeritler | Eksik CADU veya tarama satırı görüntüyü parçalayabilir |
| LoRa | CRC kontrolünden geçen çerçeveler ve desteklenen alanlar | Geçerli çerçevenin anlamlandırılmış içeriği olmayabilir |
| CW, DeepCW ve yedek çözümleme | Mors metni ve desteklenen beacon'lar | Aday metin doğrulanmamış olabilir |
| Dire Wolf / multimon-ng | Uyumlu AX.25/APRS çıktıları | Harici program ve uygun profil gerekir |
| SSTV / SSDV | Desteklenen yayınlardan görüntüler | Doğru mod, paket bütünlüğü ve yeterli sinyal gerekir |
| SatNOGS/Kaitai ve yerel parser'lar | Desteklenen uydu ölçümleri | Parser gerçek uydu çerçevesiyle eşleşmelidir |

Bağımsız FM/SSB ses incelemesi `sdr.audio_review_enabled` ile yönetilir ve örnek ayarda **kapalıdır**. Decoder'ın ürettiği medya ayrı işlenir. Bazı satırlar ek Python paketleri veya harici programlar gerektirir; bir decoder'ın kayıtlı olması, aynı modülasyonu kullanan her uydunun çözümlenebildiği anlamına gelmez.

### Web sitesi ve yayın

- [Ana sayfa](https://tayfunmuratipek.github.io/ground-station/) alıcı durumunu, öne çıkan mesajları, istatistikleri ve farklı uydu kimliklerinin sayısını gösterir.
- [Dinlenen uydular](https://tayfunmuratipek.github.io/ground-station/satellites.html) kimlikleri alfabetik sıralar. Her uydunun kayıtlı geçiş ve mesajları için ayrı sayfası vardır.
- [Arşiv](https://tayfunmuratipek.github.io/ground-station/archive.html) mesajları geçişe göre gruplar; [mesaj detayı](https://tayfunmuratipek.github.io/ground-station/message.html) uygun içerikleri, telemetriyi, medyayı, RF bilgilerini ve varsa tahmini geçiş grafiğini gösterir.
- [Canlı işlemler](https://tayfunmuratipek.github.io/ground-station/live.html) son işlemleri, decoder kuyruğunu, hataları, aktif kaydı ve planlanan geçişleri gösterir.
- `app/public_publish.py` alıcıdan ayrı çalışır. Yayınlanabilir kayıtları kuyruğa alır, değişmez arşiv sayfaları oluşturur, ayrı bir Git çalışma kopyasından gönderir ve paketi onaylamadan önce GitHub Pages üzerinden geri okur. Günlük ve alıcı durumu ayrı yoldan güncellenir.

Yayın kuralları desteklenmeyen içerikleri ve onaylı kamusal özeti olmayan bazı decode çıktılarını eler. `IQ integrity: Verified`, görüntünün veya ölçümün bilimsel doğruluğunu değil IQ dosyasının bütünlüğünü anlatır.

### Kurulum ve çalıştırma

Aktif Pi düzeninde kod `/opt/ground-station`, özel ayar `/opt/ground-station/config/station.json`, SQLite ve IQ verileri `/var/lib/ground-station` altındadır. Depolama ve SDR seçenekleri için [config.example.json](config.example.json) dosyasına bakın. Gerçek istasyon ayarlarını, veritabanını, IQ'ları, kimlik bilgilerini ve yedekleri Git'e eklemeyin.

Uyumlu bir Debian/Raspberry Pi OS sisteminde:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp config.example.json config/station.json
.venv/bin/python -m app.main
```

Çalıştırmadan önce `config/station.json` içindeki konumu, depolama yollarını ve SDR ayarlarını düzenleyin. Canlı kayıt için `sdr.enabled` değerini `true`, `sdr.capture_mode` değerini `live` yapın ve kurulu `rtl_sdr` programını belirtin. İsteğe bağlı radyo paketleri [requirements-radio.txt](requirements-radio.txt) ve [requirements-deepcw.txt](requirements-deepcw.txt) dosyalarında; harici decoder kurulumu [scripts/decoder_dependencies.sh](scripts/decoder_dependencies.sh) içinde yer alır. Örnek dosya Pi'nin canlı ayarlarının kopyası değildir.

Pi kurulumunda alıcı ve publisher ayrı systemd servisleri olarak çalışır:

```bash
systemctl status ground-station.service
systemctl status ground-station-publisher@kralmurat.service
.venv/bin/python -m app.public_publish --db /var/lib/ground-station/database/groundstation.db status
```

Tutarlı SQLite yedeği için `python -m app.database_backup --db PATH --output PATH` komutunu kullanın. Veritabanı yedeği IQ dosyalarını **içermez**.

### Testler ve sınırlar

```bash
.venv/bin/python -m unittest discover -s tests -t .
.venv/bin/python -m app.validate_public_archive web/data/public
```

Testler kayıt, depolama, kurtarma, decoder seçimi, yayın ve web verilerini kapsar. Gerçek RF başarısı ayrıca anten geometrisine, sinyal gücüne, parazite, frekans doğruluğuna, güç ve USB kararlılığına, güncel yörünge verisine ve doğru decoder profiline bağlıdır. CADU doğrulansa bile METEOR görüntüsü eksik olabilir. Bilimsel katalog kayıtları hedefleri ve parser desteğini belirtir; her geçişte geçerli ölçüm çıkacağını garanti etmez.

---

## Support / Destek

Ground Station is free and open source. Ground Station ücretsiz ve açık kaynaklıdır.

[![Buy Me a Coffee](https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png)](https://buymeacoffee.com/kralmurat)
