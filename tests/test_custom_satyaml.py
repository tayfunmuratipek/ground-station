import unittest

from unittest.mock import patch

from app.decoder_registry import DecoderRegistry
from app.gr_satellites_decoder import (
    register_gr_satellites_decoder,
)


class CustomSatYAMLTests(unittest.TestCase):

    def register(
        self,
        enabled=True,
        duplicate=False,
        available=True,
        approved=True,
        satellite_id=None,
    ):
        registry = DecoderRegistry()

        nid = satellite_id or (101098 if approved else 99999)

        system_ids = {25544}

        if duplicate:
            system_ids.add(nid)

        system_profile = {
            "norad": 25544,
            "name": "ISS",
            "transmitters": {
                "test": {"frequency": 145800000}
            },
        }

        custom_profile = {
            "norad": nid,
            "name": "Custom satellite",
            "transmitters": {
                "test": {"frequency": 435900000}
            },
        }

        system = (
            {25544: {145800000}},
            {},
            {25544: system_profile},
        )

        if duplicate:
            system[0][nid] = {436000000}
            system[2][nid] = {
                "norad": nid,
                "name": "Original system profile",
                "transmitters": {
                    "test": {"frequency": 436000000}
                },
            }

        custom = (
            {nid: {435900000}},
            {},
            {nid: custom_profile},
        )

        def load(directory):
            if directory == "/test/custom":
                return custom
            return system

        with patch(
            "app.gr_satellites_decoder.Path.is_file",
            return_value=available,
        ), patch(
            "app.gr_satellites_decoder.os.access",
            return_value=available,
        ), patch(
            "app.gr_satellites_decoder.load_supported_norad_ids",
            return_value=system_ids,
        ), patch(
            "app.gr_satellites_decoder.installed_carriers",
            side_effect=load,
        ):
            name = register_gr_satellites_decoder(
                registry,
                custom_profile_directory=(
                    "/test/custom" if enabled else None
                ),
            )

        return registry.get(name), system_ids

    def test_custom_profile_registered(self):
        definition, _ = self.register()

        self.assertIn(
            101098, definition.supported_norad_ids
        )
        self.assertIn(
            101098, definition.decoder.custom_profile_ids
        )

    def test_custom_profile_disabled_by_default(self):
        definition, _ = self.register(enabled=False)

        self.assertNotIn(
            101098, definition.supported_norad_ids
        )
        self.assertEqual(
            definition.metadata["custom_profile_count"], 0
        )

    def test_existing_system_profile_preserved(self):
        definition, _ = self.register(duplicate=True)

        self.assertEqual(
            definition.decoder.waveforms[101098]["name"],
            "Original system profile",
        )
        self.assertNotIn(
            101098, definition.decoder.custom_profile_ids
        )

    def test_dekart_overrides_existing_system_profile(self):
        definition, system_ids = self.register(
            duplicate=True, satellite_id=46493
        )

        self.assertIn(46493, system_ids)
        self.assertIn(46493, definition.decoder.custom_profile_ids)
        self.assertEqual(
            definition.decoder.waveforms[46493]["name"],
            "Custom satellite",
        )
        self.assertEqual(
            definition.carriers[46493], {435900000}
        )

    def test_original_supported_ids_not_mutated(self):
        _, system_ids = self.register()

        self.assertEqual(system_ids, {25544})

    def test_unapproved_profile_not_registered(self):
        definition, _ = self.register(approved=False)

        self.assertNotIn(
            99999, definition.supported_norad_ids
        )

    def test_unavailable_decoder_remains_unavailable(self):
        definition, _ = self.register(available=False)

        self.assertFalse(definition.available)
        self.assertIsNone(definition.decoder)

    def test_profile_counts(self):
        definition, _ = self.register()

        self.assertEqual(
            definition.metadata["profile_count"], 2
        )
        self.assertEqual(
            definition.metadata["custom_profile_count"], 1
        )


if __name__ == "__main__":
    unittest.main()
