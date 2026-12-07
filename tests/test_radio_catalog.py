import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.radio_catalog import RadioCatalog


class TestRadioCatalogFrequencyParsing(unittest.TestCase):

    def test_frequency_accepts_positive_number(self):
        self.assertEqual(
            RadioCatalog._frequency(145950000),
            145950000.0,
        )

    def test_frequency_accepts_numeric_string(self):
        self.assertEqual(
            RadioCatalog._frequency("145950000"),
            145950000.0,
        )

    def test_frequency_rejects_zero(self):
        self.assertIsNone(
            RadioCatalog._frequency(0)
        )

    def test_frequency_rejects_negative(self):
        self.assertIsNone(
            RadioCatalog._frequency(-145950000)
        )

    def test_frequency_rejects_non_finite_values(self):
        for value in ("nan", "inf", "-inf"):
            with self.subTest(value=value):
                self.assertIsNone(
                    RadioCatalog._frequency(value)
                )

    def test_frequency_accepts_values_outside_receiver_range(self):
        for frequency in (499_999, 1_766_000_001):
            with self.subTest(frequency=frequency):
                self.assertEqual(RadioCatalog._frequency(frequency), frequency)

    def test_frequency_accepts_receiver_range_boundaries(self):
        self.assertEqual(
            RadioCatalog._frequency(500000),
            500000.0,
        )
        self.assertEqual(
            RadioCatalog._frequency(1766000000),
            1766000000.0,
        )

    def test_frequency_rejects_invalid_string(self):
        self.assertIsNone(
            RadioCatalog._frequency("invalid")
        )

    def test_frequency_rejects_none(self):
        self.assertIsNone(
            RadioCatalog._frequency(None)
        )

    def test_frequency_rejects_empty_string(self):
        self.assertIsNone(
            RadioCatalog._frequency("")
        )

    def test_amsat_parses_single_integer_mhz(self):
        self.assertEqual(
            RadioCatalog._parse_amsat_frequency("145"),
            [145.0],
        )

    def test_amsat_parses_single_decimal_mhz(self):
        self.assertEqual(
            RadioCatalog._parse_amsat_frequency("145.950"),
            [145.950],
        )

    def test_amsat_parses_multiple_frequencies(self):
        self.assertEqual(
            RadioCatalog._parse_amsat_frequency(
                "145.950 / 435.800"
            ),
            [145.950, 435.800],
        )

    def test_amsat_rejects_modulation_text(self):
        self.assertEqual(
            RadioCatalog._parse_amsat_frequency(
                "2k4 GMSK"
            ),
            [],
        )

    def test_amsat_rejects_empty_value(self):
        self.assertEqual(
            RadioCatalog._parse_amsat_frequency(""),
            [],
        )

    def test_amsat_rejects_none(self):
        self.assertEqual(
            RadioCatalog._parse_amsat_frequency(None),
            [],
        )

    def test_amsat_rejects_zero(self):
        self.assertEqual(
            RadioCatalog._parse_amsat_frequency("0"),
            [],
        )


class TestRadioCatalogBandClassification(unittest.TestCase):

    def setUp(self):
        self.catalog = RadioCatalog(
            cache_dir=tempfile.mkdtemp(),
            session=Mock(),
        )

    def test_frequency_inside_receiver_band(self):
        self.assertTrue(
            self.catalog._is_in_band(
                145_000_000,
                146_000_000,
            )
        )

    def test_frequency_below_receiver_band(self):
        self.assertFalse(
            self.catalog._is_in_band(
                100_000,
                200_000,
            )
        )

    def test_frequency_above_receiver_band(self):
        self.assertFalse(
            self.catalog._is_in_band(
                1_800_000_000,
                1_900_000_000,
            )
        )

    def test_frequency_range_overlapping_lower_boundary(self):
        self.assertTrue(
            self.catalog._is_in_band(
                400_000,
                600_000,
            )
        )

    def test_frequency_range_overlapping_upper_boundary(self):
        self.assertTrue(
            self.catalog._is_in_band(
                1_700_000_000,
                1_800_000_000,
            )
        )


class TestRadioCatalogLoading(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.session = Mock()

        self.catalog = RadioCatalog(
            cache_dir=self.temp_dir.name,
            session=self.session,
        )

    def test_load_gr_satellites_supports_yml_and_yaml(self):
        directory = Path(self.temp_dir.name)

        yml_file = directory / "satellite-one.yml"
        yaml_file = directory / "satellite-two.yaml"

        yml_file.write_text(
            """
norad: 12345
name: SATELLITE-ONE
transmitters:
  beacon:
    frequency: 145950000
""",
            encoding="utf-8",
        )

        yaml_file.write_text(
            """
norad: 67890
name: SATELLITE-TWO
transmitters:
  telemetry:
    frequency: 436500000
""",
            encoding="utf-8",
        )

        with patch.object(
            self.catalog,
            "GR_SATELLITES_DIR",
            self.temp_dir.name,
        ):
            records = self.catalog._load_gr_satellites_records()

        self.assertEqual(len(records), 2)

        self.assertEqual(
            {record["norad_id"] for record in records},
            {12345, 67890},
        )

        self.assertEqual(
            {record["frequency_hz"] for record in records},
            {145950000.0, 436500000.0},
        )

    def test_fresh_cache_is_used_without_network(self):
        cache = self.catalog.satnogs_cache_path
        cache.write_text('[{"norad_cat_id": 123}]')

        with patch.object(
            self.catalog,
            "_cache_is_fresh",
            return_value=True,
        ):
            content = self.catalog._load_catalog(
                "https://example.com/catalog",
                cache,
                "test",
            )

        self.assertEqual(
            content,
            '[{"norad_cat_id": 123}]',
        )
        self.session.get.assert_not_called()

    def test_downloaded_catalog_is_cached(self):
        response = Mock(status_code=200, headers={}, links={})
        response.text = '[{"norad_cat_id": 123}]'
        self.session.get.return_value = response

        with patch.object(
            self.catalog,
            "_cache_is_fresh",
            return_value=False,
        ):
            content = self.catalog._load_catalog(
                "https://example.com/catalog",
                self.catalog.satnogs_cache_path,
                "test",
            )

        self.assertEqual(
            content,
            '[{"norad_cat_id": 123}]',
        )
        self.assertTrue(
            self.catalog.satnogs_cache_path.exists()
        )
        response.raise_for_status.assert_called_once()

    def test_empty_download_is_rejected(self):
        response = Mock(status_code=200, headers={}, links={})
        response.text = "   "
        self.session.get.return_value = response

        with patch.object(
            self.catalog,
            "_cache_is_fresh",
            return_value=False,
        ):
            with self.assertRaises(RuntimeError):
                self.catalog._load_catalog(
                    "https://example.com/catalog",
                    self.catalog.satnogs_cache_path,
                    "test",
                )

    def test_previous_cache_is_used_after_download_failure(self):
        cache = self.catalog.satnogs_cache_path
        cache.write_text("previous catalog")

        self.session.get.side_effect = RuntimeError(
            "network unavailable"
        )

        with patch.object(
            self.catalog,
            "_cache_is_fresh",
            return_value=False,
        ):
            content = self.catalog._load_catalog(
                "https://example.com/catalog",
                cache,
                "test",
            )

        self.assertEqual(
            content,
            "previous catalog",
        )

    def test_partial_download_preserves_previous_satnogs_catalog(self):
        cache = self.catalog.satnogs_cache_path
        previous = '[{"norad_cat_id": 123}, {"norad_cat_id": 456}]'
        cases = (
            (206, {}, {}),
            (200, {"Content-Range": "items 0-0/2"}, {}),
            (200, {}, {"next": {"url": "https://example.com/catalog?page=2"}}),
        )

        for status_code, headers, links in cases:
            with self.subTest(status_code=status_code, headers=headers, links=links):
                cache.write_text(previous, encoding="utf-8")
                response = Mock(
                    status_code=status_code,
                    headers=headers,
                    links=links,
                    text='[{"norad_cat_id": 123}]',
                )
                self.session.get.return_value = response

                with patch.object(self.catalog, "_cache_is_fresh", return_value=False):
                    records = self.catalog._load_satnogs_records()

                self.assertEqual([record["norad_cat_id"] for record in records], [123, 456])
                self.assertEqual(cache.read_text(encoding="utf-8"), previous)

    def _satnogs_response(self, text, next_url=None):
        links = {"next": {"url": next_url}} if next_url else {}
        return Mock(status_code=200, headers={}, links=links, text=text)

    def test_satnogs_loads_all_link_pages_before_publishing(self):
        cache = self.catalog.satnogs_cache_path
        first = self._satnogs_response('[{"norad_cat_id": 123}]', "?page=2")

        def fetch(url, **kwargs):
            if url == self.catalog.SATNOGS_API_URL:
                return first
            self.assertFalse(cache.exists())
            return self._satnogs_response('[{"norad_cat_id": 456}]')

        self.session.get.side_effect = fetch
        records = self.catalog._load_satnogs_records()
        self.assertEqual([row["norad_cat_id"] for row in records], [123, 456])
        self.assertEqual(json.loads(cache.read_text())["records"], records)
        self.assertEqual(
            self.session.get.call_args.args[0],
            self.catalog.SATNOGS_API_URL + "?page=2",
        )

    def test_satnogs_loads_counted_json_pages(self):
        self.session.get.side_effect = [
            self._satnogs_response(
                '{"count":2,"next":"?page=2","results":[{"norad_cat_id":123}]}'
            ),
            self._satnogs_response(
                '{"count":2,"next":null,"results":[{"norad_cat_id":456}]}'
            ),
        ]
        records = self.catalog._load_satnogs_records()
        self.assertEqual([row["norad_cat_id"] for row in records], [123, 456])

    def test_satnogs_missing_page_keeps_existing_cache(self):
        cache = self.catalog.satnogs_cache_path
        previous = '[{"norad_cat_id": 123}, {"norad_cat_id": 456}]'
        cache.write_text(previous, encoding="utf-8")
        self.session.get.side_effect = [
            self._satnogs_response('[{"norad_cat_id": 123}]', "?page=2"),
            OSError("second request failed"),
        ]
        with patch.object(self.catalog, "_cache_is_fresh", return_value=False):
            self.assertEqual(len(self.catalog._load_satnogs_records()), 2)
        self.assertEqual(cache.read_text(encoding="utf-8"), previous)
        self.assertEqual(self.session.get.call_count, 2)

    def test_satnogs_count_mismatch_does_not_create_cache(self):
        self.session.get.return_value = self._satnogs_response(
            '{"count":2,"next":null,"results":[{"norad_cat_id":123}]}'
        )
        with self.assertRaisesRegex(ValueError, "Incomplete SatNOGS catalog record count"):
            self.catalog._load_satnogs_records()
        self.assertFalse(self.catalog.satnogs_cache_path.exists())

    def test_duplicate_transmitter_uuid_does_not_validate_counted_snapshot(self):
        cache = self.catalog.satnogs_cache_path
        previous = '[{"norad_cat_id": 123}, {"norad_cat_id": 456}]'
        cache.write_text(previous)
        duplicate = {"uuid": "same-transmitter", "norad_cat_id": 123}
        self.session.get.side_effect = [
            self._satnogs_response(json.dumps({
                "count": 2, "next": "?page=2", "results": [duplicate],
            })),
            self._satnogs_response(json.dumps({
                "count": 2, "next": None, "results": [duplicate],
            })),
        ]

        with patch.object(self.catalog, "_cache_is_fresh", return_value=False):
            self.assertEqual(self.catalog._load_satnogs_records(), json.loads(previous))
        self.assertEqual(cache.read_text(), previous)
        self.assertFalse(self.catalog._satnogs_authoritative)

    def test_partial_download_without_cache_is_rejected(self):
        self.session.get.return_value = Mock(
            status_code=206,
            headers={},
            links={},
            text='[{"norad_cat_id": 123}]',
        )

        with self.assertRaisesRegex(RuntimeError, "Incomplete SatNOGS catalog"):
            self.catalog._load_satnogs_records()

        self.assertFalse(self.catalog.satnogs_cache_path.exists())

    def test_download_failure_without_cache_is_raised(self):
        self.session.get.side_effect = RuntimeError(
            "network unavailable"
        )

        with patch.object(
            self.catalog,
            "_cache_is_fresh",
            return_value=False,
        ):
            with self.assertRaises(RuntimeError):
                self.catalog._load_catalog(
                    "https://example.com/catalog",
                    self.catalog.satnogs_cache_path,
                    "test",
                )


if __name__ == "__main__":
    unittest.main()


class TestRadioCatalogClassification(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.catalog = RadioCatalog(
            cache_dir=self.temp_dir.name,
            session=Mock(),
        )

    def test_combines_all_sources_and_classifies_satellites(self):
        satnogs_records = [
            {
                "norad_cat_id": 100,
                "downlink_low": "145950000",
                "downlink_high": None,
                "mode": "GMSK",
                "status": "active",
                "description": "SatNOGS beacon",
            },
            {
                "norad_cat_id": 200,
                "downlink_low": "1800000000",
                "downlink_high": "1700000000",
            },
            {
                "norad_cat_id": 300,
                "downlink_low": None,
                "downlink_high": None,
            },
            {
                "invalid_record": True,
            },
            {
                "norad_cat_id": "invalid",
                "downlink_low": "145950000",
            },
        ]

        amsat_records = [
            {
                "norad_id": "100",
                "downlink": "435.800",
                "beacon": "145.900",
                "mode": "FM",
                "status": "active",
                "name": "AMSAT satellite 100",
            },
            {
                "norad_id": "500",
                "downlink": "145.950 / 435.800",
                "beacon": "",
                "mode": "GMSK",
                "status": "active",
                "name": "AMSAT satellite 500",
            },
        ]

        gr_satellites_records = [
            {
                "norad_id": 100,
                "satellite_name": "Satellite 100",
                "transmitter_name": "Beacon",
                "frequency_hz": 145800000,
                "modulation": "GMSK",
                "baudrate": 9600,
                "framing": "AX.25",
            },
            {
                "norad_id": 400,
                "satellite_name": "Satellite 400",
                "transmitter_name": "Telemetry",
                "frequency_hz": 435000000,
                "modulation": "BPSK",
                "baudrate": None,
                "framing": None,
            },
        ]

        with (
            patch.object(
                self.catalog,
                "_load_satnogs_records",
                return_value=satnogs_records,
            ),
            patch.object(
                self.catalog,
                "_load_amsat_records",
                return_value=amsat_records,
            ),
            patch.object(
                self.catalog,
                "_load_gr_satellites_records",
                return_value=gr_satellites_records,
            ),
            patch(
                "app.radio_catalog.save_radio_frequencies",
                return_value=7,
            ) as save_mock,
        ):
            result = self.catalog.classify(
                [100, 200, 300, 400, 500, 600]
            )

        self.assertEqual(
            result["candidate_ids"],
            {100, 200, 400, 500},
        )
        self.assertEqual(
            result["outside_only_ids"],
            set(),
        )
        self.assertEqual(
            result["no_frequency_ids"],
            {300},
        )
        self.assertEqual(
            result["unknown_ids"],
            {600},
        )

        self.assertEqual(
            result["source_membership"][100],
            {"satnogs", "amsat", "gr_satellites"},
        )

        self.assertEqual(
            result["source_membership"][500],
            {"amsat"},
        )

        self.assertEqual(
            result["statistics"]["total_satellites"],
            6,
        )
        self.assertEqual(
            result["statistics"]["in_band"],
            4,
        )
        self.assertEqual(
            result["statistics"]["outside_only"],
            0,
        )
        self.assertEqual(
            result["statistics"]["no_catalog_record"],
            1,
        )
        self.assertEqual(
            result["statistics"]["no_downlink_frequency"],
            1,
        )

        self.assertEqual(
            result["statistics"]["satnogs_transmitter_records"],
            5,
        )
        self.assertEqual(
            result["statistics"]["amsat_records"],
            2,
        )
        self.assertEqual(
            result["statistics"]["gr_satellites_files"],
            2,
        )
        self.assertEqual(
            result["statistics"]["gr_satellites_transmitters"],
            2,
        )

        self.assertEqual(
            result["statistics"]["satnogs_candidates"],
            2,
        )
        self.assertEqual(
            result["statistics"]["amsat_candidates"],
            2,
        )
        self.assertEqual(
            result["statistics"]["gr_satellites_candidates"],
            2,
        )

        details_100 = result["frequency_details"][100]

        self.assertEqual(len(details_100), 4)

        satnogs_detail = next(
            item for item in details_100
            if item["source"] == "satnogs"
        )

        self.assertEqual(
            satnogs_detail["low_hz"],
            145950000,
        )
        self.assertEqual(
            satnogs_detail["high_hz"],
            145950000,
        )

        amsat_details = [
            item for item in details_100
            if item["source"] == "amsat"
        ]

        self.assertEqual(
            {item["low_hz"] for item in amsat_details},
            {435800000, 145900000},
        )

        gr_detail = next(
            item for item in details_100
            if item["source"] == "gr_satellites"
        )

        self.assertEqual(
            gr_detail["mode"],
            "GMSK / 9600 baud / AX.25",
        )

        save_mock.assert_called_once_with(
            result["frequency_details"],
            reconcile_sources={
                "amsat",
                "gr_satellites",
            },
        )

    def test_satnogs_preserves_downlink_endpoints_across_receiver_band(self):
        records = [
            {"norad_cat_id": 100, "downlink_low": 2_200_000_000,
             "downlink_high": 2_250_000_000},
            {"norad_cat_id": 200, "downlink_low": 400_000,
             "downlink_high": 1_800_000_000},
            {"norad_cat_id": 300, "downlink_high": 2_200_000_000},
            {"norad_cat_id": 400, "downlink_low": 145_800_000,
             "downlink_high": 145_800_000},
            {"norad_cat_id": 500, "downlink_low": 0, "downlink_high": "nan"},
        ]
        with (
            patch.object(self.catalog, "_load_satnogs_records", return_value=records),
            patch.object(self.catalog, "_load_amsat_records", return_value=[]),
            patch.object(self.catalog, "_load_gr_satellites_records", return_value=[]),
            patch("app.radio_catalog.save_radio_frequencies"),
        ):
            result = self.catalog.classify([100, 200, 300, 400, 500])

        self.assertEqual(result["outside_only_ids"], {100, 300})
        self.assertEqual(result["candidate_ids"], {200, 400})
        self.assertEqual(result["no_frequency_ids"], {500})
        for norad_id, expected in {
            100: (2_200_000_000, 2_250_000_000, "range"),
            200: (400_000, 1_800_000_000, "range"),
            300: (2_200_000_000, 2_200_000_000, "incomplete"),
            400: (145_800_000, 145_800_000, "exact"),
        }.items():
            with self.subTest(norad_id=norad_id):
                detail, = result["frequency_details"][norad_id]
                self.assertEqual(
                    (detail["low_hz"], detail["high_hz"], detail["frequency_type"]),
                    expected,
                )

    def test_reconciles_only_sources_with_valid_records(self):
        satnogs_records = [
            {"norad_cat_id": "invalid", "downlink_low": "145950000"},
            {"norad_cat_id": 100, "downlink_low": None, "downlink_high": None},
        ]
        amsat_records = [
            {"norad_id": "invalid", "downlink": "145.950"},
        ]
        gr_satellites_records = []

        with (
            patch.object(
                self.catalog,
                "_load_satnogs_records",
                return_value=satnogs_records,
            ),
            patch.object(
                self.catalog,
                "_load_amsat_records",
                return_value=amsat_records,
            ),
            patch.object(
                self.catalog,
                "_load_gr_satellites_records",
                return_value=gr_satellites_records,
            ),
            patch(
                "app.radio_catalog.save_radio_frequencies",
                return_value=0,
            ) as save_mock,
        ):
            self.catalog.classify([100])

        save_mock.assert_called_once()
        self.assertEqual(
            save_mock.call_args.kwargs["reconcile_sources"],
            set(),
        )

    def test_uncounted_source_without_downlink_does_not_authorize_reconciliation(self):
        with (
            patch.object(
                self.catalog,
                "_load_satnogs_records",
                return_value=[
                    {
                        "norad_cat_id": 300,
                        "downlink_low": None,
                        "downlink_high": None,
                    },
                ],
            ),
            patch.object(
                self.catalog,
                "_load_amsat_records",
                return_value=[],
            ),
            patch.object(
                self.catalog,
                "_load_gr_satellites_records",
                return_value=[],
            ),
            patch(
                "app.radio_catalog.save_radio_frequencies",
                return_value=0,
            ) as save_mock,
        ):
            self.catalog.classify([300])

        self.assertEqual(
            save_mock.call_args.kwargs["reconcile_sources"],
            set(),
        )

if __name__ == "__main__":
    unittest.main()
