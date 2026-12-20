"""Conservative message verification without inventing RF evidence."""

VERSION = "0.2.0"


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

    if meta.get("verified") == False:
        result["reasons"].append("decoder_verification_failed")

    # Confirmed failures and insufficient evidence are different.
    if result["reasons"]:
        result["publication_status"] = "technical_only"

    previous = meta.get("verification") or {}
    review_reasons = []

    # Preserve previous quarantine decisions.
    if previous.get("publication_status") == "technical_only":
        review_reasons.append("previous_quarantine")

    # LilacSat deframer output may contain transport fragments,
    # rather than complete application packets.
    if protocol in {"SATYAML.LILACSAT-1", "LILACSAT-1"}:
        review_reasons.append("transport_packet_unverified")

    # FEC output and generic CSP parsing alone do not establish
    # packet integrity or satellite identity.
    if protocol in {"SATYAML.U482C", "U482C"}:
        review_reasons.append("u482c_integrity_identity_unverified")

    if review_reasons:
        result["publication_status"] = "technical_only"
        result["review_status"] = "unverified"
        result["review_reasons"] = review_reasons
        result["review_reason"] = previous.get(
            "review_reason",
            "Insufficient protocol and satellite identity evidence",
        )

    return result


def enrich_message(message):
    meta = message.setdefault("metadata", {})
    result = classify(message)
    meta["verification"] = result

    if result["reasons"]:
        meta["verified"] = False

    return message
