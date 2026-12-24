"""Conservative message verification without inventing RF evidence."""

VERSION = "0.4.0"


def classify(message):
    meta = message.get("metadata") or {}
    protocol = str(message.get("protocol") or "").upper()
    analysis = meta.get("protocol_analysis") or {}
    application = meta.get("application_telemetry") or {}

    result = {
        "version": VERSION,
        "frame_status": "extracted",
        "integrity_status": "unknown",
        "structure_status": "unknown",
        "identity_status": "unverified",
        "payload_status": "uninterpreted",
        "science_status": "unverified",
        "publication_status": "legacy_eligible",
        "reasons": [],
    }

    if message.get("decode_status") != "decoded":
        result["frame_status"] = "not_decoded"
        result["publication_status"] = "technical_only"
        return result

    if (
        message.get("decoder") == "science_beacon"
        and message.get("message_type") == "rf_beacon_observation"
    ):
        result.update({
            "frame_status": "not_applicable",
            "integrity_status": "not_applicable",
            "payload_status": "not_applicable",
            "publication_status": "technical_only",
            "review_status": "unverified",
            "review_reason": (
                "Ground station RF observation; "
                "scientific validation pending"
            ),
        })
        return result

    crc_values = [
        meta.get("crc_valid"),
        meta.get("crc_ok"),
    ]

    if any(value == False for value in crc_values):
        result["integrity_status"] = "failed"
        result["reasons"].append("crc_failed")
    elif any(value == True for value in crc_values):
        result["integrity_status"] = "crc_verified"

    if analysis.get("structure_valid") == False:
        result["structure_status"] = "invalid"
        result["reasons"].append("invalid_protocol_structure")
    elif analysis.get("structure_valid") == True:
        result["structure_status"] = "valid"

    identity = application.get("identity_status")

    if identity == "mismatch":
        result["identity_status"] = "mismatch"
        result["reasons"].append("satellite_identity_mismatch")
    elif identity == "consistent":
        result["identity_status"] = "consistent"

    if application.get("decoded_text") or analysis.get("decoded_text"):
        result["payload_status"] = "text_interpreted"
    elif application:
        result["payload_status"] = "experimental"
    elif meta.get("satellite_measurements"):
        result["payload_status"] = "telemetry_parsed"

    # Received audio is not a verified telemetry packet.
    # Never override a confirmed failure or previous quarantine.
    if (
        message.get("decoder") in ("cw", "audio")
        and meta.get("verified") is False
    ):
        from app.audio_verification import evidence

        previous = meta.get("verification") or {}

        if (
            not result["reasons"]
            and previous.get("publication_status") != "technical_only"
            and not previous.get("reasons")
        ):
            audio = evidence(message)

            if audio is not None:
                result.update({
                    "frame_status": "not_applicable",
                    "integrity_status": "not_applicable",
                    "structure_status": "not_applicable",
                    "payload_status": "not_applicable",
                    "publication_status": audio["publication_status"],
                    "review_status": "unverified",
                    "review_reasons": [
                        "received_audio_unverified"
                    ],
                })
                return result

    if meta.get("verified") == False:
        result["reasons"].append("decoder_verification_failed")

    # Confirmed failures and insufficient evidence are different.
    if result["reasons"]:
        result["publication_status"] = "technical_only"

    previous = meta.get("verification") or {}
    review_reasons = []

    transport_protocols = {
        "SATYAML.LILACSAT-1", "LILACSAT-1"
    }

    u482c_protocols = {
        "SATYAML.U482C", "U482C"
    }

    expected_review_reason = (
        "transport_packet_unverified"
        if protocol in transport_protocols
        else "u482c_integrity_identity_unverified"
        if protocol in u482c_protocols
        else None
    )

    previous_reasons = set(previous.get("review_reasons") or [])

    recoverable_quarantine = (
        expected_review_reason is not None
        and expected_review_reason in previous_reasons
        and previous_reasons <= {
            expected_review_reason,
            "previous_quarantine",
        }
        and not previous.get("reasons")
        and previous.get("review_reason") in (
            None,
            "Insufficient protocol and satellite identity evidence",
        )
    )

    if previous.get("publication_status") == "technical_only":
        if not recoverable_quarantine:
            review_reasons.append("previous_quarantine")

    if protocol in transport_protocols:
        review_reasons.append("transport_packet_unverified")

    if protocol in u482c_protocols:
        if not (
            result["integrity_status"] == "crc_verified"
            and result["identity_status"] == "consistent"
        ):
            review_reasons.append(
                "u482c_integrity_identity_unverified"
            )

    if review_reasons:
        result["review_status"] = "unverified"
        result["review_reasons"] = review_reasons
        if (
            previous.get("publication_status") == "technical_only"
            and not recoverable_quarantine
            and previous.get("review_reason")
        ):
            result["review_reason"] = previous["review_reason"]
        else:
            result["review_reason"] = (
                "Insufficient protocol and satellite identity evidence"
            )

        if result["reasons"] or "previous_quarantine" in review_reasons:
            result["publication_status"] = "technical_only"
        else:
            try:
                payload = bytes.fromhex(message.get("payload_hex") or "")
            except (ValueError, TypeError):
                payload = b""

            if not payload:
                result["publication_status"] = "technical_only"
            elif protocol in transport_protocols:
                transport = meta.get("transport_analysis") or {}

                if transport.get("status") == "raw_transport_chunk":
                    result["publication_status"] = "raw_transport_eligible"
                else:
                    result["publication_status"] = "unverified_eligible"
            else:
                result["publication_status"] = "unverified_eligible"

    return result


def enrich_message(message):
    meta = message.setdefault("metadata", {})
    result = classify(message)
    meta["verification"] = result

    if result["reasons"]:
        meta["verified"] = False

    return message
