
import unittest

from app.decoder_registry import (
    DecoderDefinition,
    DecoderRegistrationError,
    DecoderRegistry,
)


class TestDecoderRegistry(unittest.TestCase):

    def setUp(self):
        self.registry = DecoderRegistry()

    def test_register_decoder(self):
        name = self.registry.register(
            DecoderDefinition(
                name="AX25 Decoder",
                protocols={"AX25"},
                modulations={"AFSK"},
                available=False,
            )
        )

        self.assertEqual(name, "ax25 decoder")
        self.assertIsNotNone(self.registry.get(name))

    def test_duplicate_registration_rejected(self):
        definition = DecoderDefinition(name="test")

        self.registry.register(definition)

        with self.assertRaises(DecoderRegistrationError):
            self.registry.register(definition)

    def test_empty_name_rejected(self):
        with self.assertRaises(DecoderRegistrationError):
            self.registry.register(
                DecoderDefinition(name="  ")
            )

    def test_available_decoder_requires_callable(self):
        with self.assertRaises(DecoderRegistrationError):
            self.registry.register(
                DecoderDefinition(
                    name="invalid",
                    available=True,
                )
            )

    def test_register_available_decoder(self):
        def decoder(payload):
            return payload

        self.registry.register(
            DecoderDefinition(
                name="test",
                available=True,
                decoder=decoder,
            )
        )

        definition = self.registry.get("TEST")

        self.assertTrue(definition.available)
        self.assertEqual(definition.decoder(b"data"), b"data")

    def test_registration_normalizes_capabilities(self):
        self.registry.register(
            DecoderDefinition(
                name="AX25",
                protocols={"ax25", " AX100 "},
                modulations={"afsk"},
                data_formats={"ssdv"},
            )
        )

        definition = self.registry.get("ax25")

        self.assertEqual(
            definition.protocols,
            {"AX25", "AX100"},
        )
        self.assertEqual(
            definition.modulations,
            {"AFSK"},
        )
        self.assertEqual(
            definition.data_formats,
            {"SSDV"},
        )

    def test_find_by_protocol_and_modulation(self):
        self.registry.register(
            DecoderDefinition(
                name="ax25-afsk",
                protocols={"AX25"},
                modulations={"AFSK"},
            )
        )

        self.registry.register(
            DecoderDefinition(
                name="gmsk-decoder",
                protocols={"AX100"},
                modulations={"GMSK"},
            )
        )

        matches = self.registry.find_compatible(
            protocols={"AX25"},
            modulations={"AFSK"},
            available_only=False,
        )

        self.assertEqual(
            [item.name for item in matches],
            ["ax25-afsk"],
        )

    def test_multiple_requested_capabilities_use_any_match(self):
        self.registry.register(
            DecoderDefinition(
                name="multi-protocol",
                protocols={"AX25", "AX100"},
                modulations={"AFSK", "GMSK"},
            )
        )

        matches = self.registry.find_compatible(
            protocols={"AX100"},
            modulations={"GMSK"},
            available_only=False,
        )

        self.assertEqual(len(matches), 1)

    def test_available_only_filter(self):
        self.registry.register(
            DecoderDefinition(name="unavailable")
        )

        self.registry.register(
            DecoderDefinition(
                name="available",
                available=True,
                decoder=lambda payload: payload,
            )
        )

        matches = self.registry.find_compatible()

        self.assertEqual(
            [item.name for item in matches],
            ["available"],
        )

    def test_list_decoders(self):
        self.registry.register(
            DecoderDefinition(name="zebra")
        )
        self.registry.register(
            DecoderDefinition(name="alpha")
        )

        definitions = self.registry.list_decoders()

        self.assertEqual(
            [item.name for item in definitions],
            ["alpha", "zebra"],
        )

    def test_unregister_decoder(self):
        self.registry.register(
            DecoderDefinition(name="test")
        )

        self.assertTrue(self.registry.unregister("TEST"))
        self.assertIsNone(self.registry.get("test"))

    def test_unregister_missing_decoder(self):
        self.assertFalse(
            self.registry.unregister("missing")
        )

    def test_symbol_rate_filter(self):
        self.registry.register(
            DecoderDefinition(
                name="ax25-1200",
                protocols={"AX25"},
                supported_symbol_rates={1200},
            )
        )

        self.registry.register(
            DecoderDefinition(
                name="ax25-9600",
                protocols={"AX25"},
                supported_symbol_rates={9600},
            )
        )

        matches = self.registry.find_compatible(
            protocols={"AX25"},
            symbol_rate=1200,
            available_only=False,
        )

        self.assertEqual(
            [item.name for item in matches],
            ["ax25-1200"],
        )

    def test_symbol_rate_unspecified_is_not_restricted(self):
        self.registry.register(
            DecoderDefinition(
                name="generic",
                protocols={"AX25"},
                supported_symbol_rates={1200},
            )
        )

        matches = self.registry.find_compatible(
            protocols={"AX25"},
            available_only=False,
        )

        self.assertEqual(len(matches), 1)

    def test_invalid_symbol_rate_rejected(self):
        with self.assertRaises(DecoderRegistrationError):
            self.registry.register(
                DecoderDefinition(
                    name="invalid-rate",
                    supported_symbol_rates={0},
                )
            )

    def test_invalid_metadata_rejected(self):
        with self.assertRaises(DecoderRegistrationError):
            self.registry.register(
                DecoderDefinition(
                    name="invalid-metadata",
                    metadata="invalid",
                )
            )

    def test_describe_registry(self):
        self.registry.register(
            DecoderDefinition(name="unavailable")
        )

        self.registry.register(
            DecoderDefinition(
                name="available",
                available=True,
                decoder=lambda payload: payload,
            )
        )

        result = self.registry.describe()

        self.assertEqual(result["total"], 2)
        self.assertEqual(result["available"], 1)
        self.assertEqual(result["unavailable"], 1)
        self.assertEqual(len(result["decoders"]), 2)

    def test_specific_decoder_precedes_fallback(self):
        self.registry.register(
            DecoderDefinition(
                name="specific-ax25",
                protocols={"AX25"},
                modulations={"AFSK"},
                available=True,
                decoder=lambda iq, context: [],
            )
        )
        self.registry.register(
            DecoderDefinition(
                name="gr-satellites",
                available=True,
                decoder=lambda iq, context: [],
                fallback=True,
            )
        )

        matches = self.registry.find_compatible(
            protocols={"AX25"},
            modulations={"AFSK"},
        )

        self.assertEqual([item.name for item in matches], ["specific-ax25"])

    def test_fallback_used_when_no_specific_decoder_matches(self):
        self.registry.register(
            DecoderDefinition(
                name="gr-satellites",
                available=True,
                decoder=lambda iq, context: [],
                fallback=True,
            )
        )

        matches = self.registry.find_compatible(
            protocols={"UNKNOWN"},
            modulations={"UNKNOWN"},
        )

        self.assertEqual([item.name for item in matches], ["gr-satellites"])

    def test_fallback_requires_matching_norad_id(self):
        self.registry.register(
            DecoderDefinition(
                name="gr-satellites",
                available=True,
                decoder=lambda iq, context: [],
                fallback=True,
                supported_norad_ids={25544, 43466},
            )
        )

        matches = self.registry.find_compatible(
            protocols={"UNKNOWN"},
            modulations={"UNKNOWN"},
            norad_id=25544,
        )

        self.assertEqual(
            [item.name for item in matches],
            ["gr-satellites"],
        )

    def test_fallback_rejects_unsupported_norad_id(self):
        self.registry.register(
            DecoderDefinition(
                name="gr-satellites",
                available=True,
                decoder=lambda iq, context: [],
                fallback=True,
                supported_norad_ids={25544, 43466},
            )
        )

        matches = self.registry.find_compatible(
            protocols={"UNKNOWN"},
            modulations={"UNKNOWN"},
            norad_id=99999,
        )

        self.assertEqual(matches, [])

    def test_fallback_rejects_non_numeric_norad_id(self):
        self.registry.register(
            DecoderDefinition(
                name="gr-satellites",
                available=True,
                decoder=lambda iq, context: [],
                fallback=True,
                supported_norad_ids={25544, 43466},
            )
        )

        matches = self.registry.find_compatible(
            protocols={"UNKNOWN"},
            modulations={"UNKNOWN"},
            norad_id="abc",
        )

        self.assertEqual(matches, [])

    def test_fallback_rejects_non_positive_norad_id(self):
        self.registry.register(
            DecoderDefinition(
                name="gr-satellites",
                available=True,
                decoder=lambda iq, context: [],
                fallback=True,
                supported_norad_ids={25544, 43466},
            )
        )

        for norad_id in (0, -1):
            with self.subTest(norad_id=norad_id):
                matches = self.registry.find_compatible(
                    protocols={"UNKNOWN"},
                    modulations={"UNKNOWN"},
                    norad_id=norad_id,
                )

                self.assertEqual(matches, [])

    def test_fallback_can_be_excluded(self):
        self.registry.register(
            DecoderDefinition(
                name="gr-satellites",
                available=True,
                decoder=lambda iq, context: [],
                fallback=True,
            )
        )

        matches = self.registry.find_compatible(
            protocols={"UNKNOWN"},
            modulations={"UNKNOWN"},
            include_fallback=False,
        )

        self.assertEqual(matches, [])

if __name__ == "__main__":
    unittest.main()
