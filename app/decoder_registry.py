from app.transmitter_match import match
from dataclasses import dataclass, field
from typing import Any, Callable


class DecoderRegistrationError(ValueError):
    """Raised when a decoder registration is invalid."""


@dataclass
class DecoderDefinition:
    name: str
    protocols: set[str] = field(default_factory=set)
    modulations: set[str] = field(default_factory=set)
    data_formats: set[str] = field(default_factory=set)
    supported_symbol_rates: set[int] = field(default_factory=set)
    description: str = ""
    available: bool = False
    decoder: Callable | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    fallback: bool = False
    waveforms: dict | None = None
    carriers: dict = field(default_factory=dict)
    supported_norad_ids: set[int] | None = None

class DecoderRegistry:

    def __init__(self):
        self._decoders: dict[str, DecoderDefinition] = {}

    def register(self, definition: DecoderDefinition):
        if not isinstance(definition, DecoderDefinition):
            raise DecoderRegistrationError(
                "definition must be a DecoderDefinition"
            )

        name = definition.name.strip().lower()

        if not name:
            raise DecoderRegistrationError(
                "decoder name cannot be empty"
            )

        if name in self._decoders:
            raise DecoderRegistrationError(
                f"Decoder already registered: {name}"
            )

        if definition.available and not callable(definition.decoder):
            raise DecoderRegistrationError(
                "An available decoder must provide a callable"
            )

        if not isinstance(definition.metadata, dict):
            raise DecoderRegistrationError(
                "decoder metadata must be a dictionary"
            )

        normalized = DecoderDefinition(
            name=name,
            protocols={
                str(value).strip().upper()
                for value in definition.protocols
                if str(value).strip()
            },
            modulations={
                str(value).strip().upper()
                for value in definition.modulations
                if str(value).strip()
            },
            data_formats={
                str(value).strip().upper()
                for value in definition.data_formats
                if str(value).strip()
            },
            supported_symbol_rates={
                int(value)
                for value in definition.supported_symbol_rates
            },
            description=str(definition.description),
            available=bool(definition.available),
            decoder=definition.decoder,
            metadata=dict(definition.metadata),
            waveforms=definition.waveforms,
            carriers=dict(definition.carriers),
            fallback=bool(definition.fallback),
            supported_norad_ids=(
                None
                if definition.supported_norad_ids is None
                else {
                    int(value)
                    for value in definition.supported_norad_ids
                }
            ),
        )

        if any(
            rate <= 0
            for rate in normalized.supported_symbol_rates
        ):
            raise DecoderRegistrationError(
                "Symbol rates must be positive"
            )

        self._decoders[name] = normalized
        return name

    def unregister(self, name):
        normalized_name = str(name).strip().lower()

        if normalized_name not in self._decoders:
            return False

        del self._decoders[normalized_name]
        return True

    def get(self, name):
        return self._decoders.get(
            str(name).strip().lower()
        )

    def list_decoders(self, available_only=False):
        definitions = sorted(
            self._decoders.values(),
            key=lambda item: item.name,
        )

        if available_only:
            definitions = [
                item for item in definitions
                if item.available
            ]

        return definitions

    def _matches_capabilities(
        self,
        definition,
        protocols,
        modulations,
        data_formats,
        symbol_rate,
    ):
        if (
            protocols
            and not protocols.intersection(definition.protocols)
        ):
            return False

        if (
            modulations
            and not modulations.intersection(definition.modulations)
        ):
            return False

        if (
            data_formats
            and not data_formats.intersection(definition.data_formats)
        ):
            return False

        if (
            symbol_rate is not None
            and definition.supported_symbol_rates
            and int(symbol_rate)
            not in definition.supported_symbol_rates
        ):
            return False

        return True

    def find_compatible(
        self,
        protocols=None,
        modulations=None,
        data_formats=None,
        symbol_rate=None,
        available_only=True,
        include_fallback=True,
        norad_id=None,
        frequency_hz=None,
    ):
        normalized_norad_id = None

        if norad_id is not None:
            try:
                normalized_norad_id = int(norad_id)
            except (TypeError, ValueError):
                return []

            if normalized_norad_id <= 0:
                return []

        requested_protocols = {
            str(value).strip().upper()
            for value in (protocols or [])
        }

        requested_modulations = {
            str(value).strip().upper()
            for value in (modulations or [])
        }

        requested_formats = {
            str(value).strip().upper()
            for value in (data_formats or [])
        }

        normal_matches = []
        fallback_matches = []

        for definition in self._decoders.values():
            if available_only and not definition.available:
                continue

            if (definition.supported_norad_ids is not None
                    and normalized_norad_id not in definition.supported_norad_ids):
                continue
            # FORMOSAT-7 FM1 transmits a continuous scientific
            # RF beacon, not a keyed Morse message.
            if (
                definition.name == "cw"
                and normalized_norad_id == 44349
                and frequency_hz == 400900000
            ):
                continue

            carriers = definition.carriers
            if carriers and frequency_hz is not None:
                if frequency_hz not in carriers.get(normalized_norad_id, ()):
                    continue

            if definition.name in ("direwolf", "multimon-ng") and definition.supported_symbol_rates:
                if symbol_rate and float(symbol_rate) == 4800 and requested_modulations != {"GMSK"}:
                    continue
                if not symbol_rate or float(symbol_rate) not in definition.supported_symbol_rates or (
                        (float(symbol_rate) in (1200,2400)) != (requested_modulations == {"AFSK"})):
                    continue
            if definition.waveforms is not None and not match(
                    definition.waveforms.get(normalized_norad_id), frequency_hz,
                    requested_protocols, requested_modulations, symbol_rate):
                continue
            if definition.fallback:
                if not include_fallback:
                    continue

                fallback_matches.append(definition)
                continue

            if self._matches_capabilities(
                definition,
                requested_protocols,
                requested_modulations,
                requested_formats,
                symbol_rate,
            ):
                normal_matches.append(definition)

        # Specific decoders always take precedence.
        # A matched SatYAML profile already runs the AX.25 fallbacks in the same job.
        if (normal_matches and all(m.name in ("direwolf","multimon-ng") for m in normal_matches)
                and any(m.name=="gr-satellites" and m.waveforms for m in fallback_matches)):
            normal_matches = []
        matches = normal_matches

        # Use fallback decoders only when no specific decoder matches.
        if not matches and include_fallback:
            matches = fallback_matches

        return sorted(
            matches,
            key=lambda item: item.name,
        )

    def describe(self):
        definitions = self.list_decoders()

        return {
            "total": len(definitions),
            "available": sum(
                1 for item in definitions
                if item.available
            ),
            "unavailable": sum(
                1 for item in definitions
                if not item.available
            ),
            "decoders": [
                {
                    "name": item.name,
                    "protocols": sorted(item.protocols),
                    "modulations": sorted(item.modulations),
                    "data_formats": sorted(item.data_formats),
                    "supported_symbol_rates": sorted(
                        item.supported_symbol_rates
                    ),
                    "available": item.available,
                    "description": item.description,
                    "fallback": item.fallback,
                    "supported_norad_ids": (
                        sorted(item.supported_norad_ids)
                        if item.supported_norad_ids is not None
                        else None
                    ),
                    "supported_norad_count": (
                        len(item.supported_norad_ids)
                        if item.supported_norad_ids is not None
                        else None
                    ),
                }
                for item in definitions
            ],
        }
