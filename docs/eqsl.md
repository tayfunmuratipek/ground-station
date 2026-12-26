# Receive-only satellite reports

Run DeepCW first for every CW job. An empty result falls through to the
continuous Morse decoder. The old envelope search stays limited to short
recordings. For the identified Japanese beacons, DeepCW can also search up
to eight short, near-nominal intervals when the pass-wide fit fails. Disjoint
bursts remain separate in the metadata. Their audio preserves the gaps.

The output of Morse recognition is a candidate. Do not repair characters
using expected text. Do not submit a reception on the strength of a pass
prediction, a signal peak, or a filename. Do not treat an IQ checksum as
packet integrity. Numeric CW values stay local pending validation.

| Target | Reception and evidence | Operator or catalog |
|---|---|---|
| MAGNARO-II 68798 | Tigris 145.850 MHz JJ2YXF, Piscis 436.325 MHz JJ2YXG. CW evidence can accompany a PDF QSL request. Use the station callsign, not the satellite callsign. | [Operation and decoder workbook](https://nanosat.nuae.nagoya-u.ac.jp/MAGNARO_web/html_MAGNARO/OPERATION_MAGNARO.html) · [Report](https://nanosat.nuae.nagoya-u.ac.jp/MAGNARO_web/html_MAGNARO/REPORTING_MAGNARO.html) |
| WASEDA-SAT-ZERO-II 68797 | 437.200 MHz. Require a complete WS record. Use 5 V × count / 4096 for 12-bit fields. Keep thermistor and strain readings as voltages. | [University reception guide](https://www.miyashita.mmech.waseda.ac.jp/Waseda-Sat-Zero2/reception.html) |
| FSI-SAT2 68792 | 437.175 MHz. CW JS1YQU and separate passive SSTV listening. No command transmission. No borrowed calibration from the earlier spacecraft. | [SatNOGS](https://db.satnogs.org/satellite/98326/) · [Operator](https://trifne.futuresci.org/fsi-sat2/) |
| FUNcube-1 39444 | 145.935 MHz, 1200 Bd DBPSK, AO-40 FEC. Require valid FC1FM frames. The operator describes QSL issuance after upload to its Warehouse. This software does not upload to it. | [AMSAT-UK](https://amsat-uk.org/satellites/comms/funcube-1/) · [QSL announcement](https://funcube.org.uk/news/) |
| AO-7 7530 | Review beacon receptions locally. Neither isolated CW letters nor transponder traffic establish satellite identity. | [AMSAT](https://www.amsat.org/two-way-satellites/ao-7/) |
| KOSEN-2R 68793 | Frequency assignments are disputed. Retain 436.750 MHz for review only. Exclude 436.830 MHz CW attributed to ARICA-2. Do not infer LoRa parameters from a mixed amateur listing. | [SatNOGS transmitter notes](https://db.satnogs.org/satellite/BTSI-3823-5594-6119-2611/) |

The MAGNARO workbook example has 16 and 12 hexadecimal digits after
the identifier. Only decode those groups from the same transcription.
The first two bytes represent battery current and voltage in the workbook.
A short identification beacon is insufficient. Verify the current mission
format before using these values scientifically.

Test the enrollment and final batch checks together. A valid unverified
Morse candidate retains its original text, WAV, unverified status and zero
science score. The automatic publisher must re-read the payload type,
content and frequency from the original message. Do not clear an existing
quarantine to republish it. Report submission and public disclosure are
separate decisions from local decoding.

FSI-SAT2 transmits JS1YQU FSISAT followed by a mode code, including 0.
Require two complete CW records on 437.175 MHz before presenting a candidate.
Show only the literal V and A fields and retain D without assigning a unit.
These readings have no independent checksum and are excluded from science
statistics. The [operator contact form](https://trifne.futuresci.org/contactform/)
offers a QSL Report category. No external submission is automatic.
