"""Verify the archive and media files that will be shipped to GitHub Pages."""

import argparse
import hashlib
from pathlib import Path
import re

from app.public_export import FORMATS
from app.public_publish import load_index, page_messages, read_json


MEDIA_PATH = re.compile(r"media/([a-f0-9]{64})(\.[a-z0-9]+)")
LEGACY_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\.json")


def verify_publication_history(public, indexed_messages):
    registry_path = public / "retractions.json"
    publications = public / "publications"

    withdrawn = {}

    if registry_path.exists():
        registry = read_json(registry_path)

        if (
            not isinstance(registry, dict)
            or registry.get("schema_version") != 1
            or not isinstance(registry.get("messages"), dict)
        ):
            raise ValueError("Invalid retraction registry")

        withdrawn = registry["messages"]

        for mid, entry in withdrawn.items():
            if (
                not re.fullmatch(r"(?:msg-[0-9]+|orbcomm-[0-9]{14})", mid)
                or not isinstance(entry, dict)
                or not isinstance(entry.get("reason"), str)
                or not entry["reason"].strip()
                or not isinstance(entry.get("withdrawn_at"), str)
                or not entry["withdrawn_at"].strip()
            ):
                raise ValueError(f"Invalid retraction entry: {mid}")

            if mid in indexed_messages:
                raise ValueError(f"Withdrawn message still indexed: {mid}")

            if (public / "metadata" / f"{mid}.json").exists():
                raise ValueError(f"Withdrawn message metadata exists: {mid}")

    if not publications.exists():
        if withdrawn:
            raise ValueError("Retractions exist without publication history")
        return

    receipts = {}

    for file in sorted(publications.glob("*.json")):
        receipt = read_json(file)

        if (
            not isinstance(receipt, dict)
            or receipt.get("schema_version") != 1
            or receipt.get("batch_id") != file.stem
            or not isinstance(receipt.get("messages"), dict)
        ):
            raise ValueError(f"Invalid publication receipt: {file.name}")

        for mid, page in receipt["messages"].items():
            if not re.fullmatch(r"(?:msg-[0-9]+|orbcomm-[0-9]{14})", mid):
                raise ValueError(f"Invalid receipt message ID: {mid}")

            if not isinstance(page, str) or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}/page-[0-9]+-[a-f0-9]{64}[.]json",
                page,
            ):
                raise ValueError(f"Invalid historical page: {page}")

            if mid in receipts:
                raise ValueError(f"Duplicate publication receipt ID: {mid}")

            receipts[mid] = page

    if not set(withdrawn).issubset(receipts):
        raise ValueError("Retraction without historical receipt")

    affected_pages = {
        receipts[mid] for mid in withdrawn
    }

    for mid, original_page in receipts.items():
        if mid in withdrawn:
            continue

        current_page = indexed_messages.get(mid)

        if current_page is None:
            raise ValueError(f"Published message missing without retraction: {mid}")

        if current_page != original_page:
            if original_page not in affected_pages:
                raise ValueError(f"Unexplained archive relocation: {mid}")

            if current_page.split("/")[0] != original_page.split("/")[0]:
                raise ValueError(f"Relocated message changed archive date: {mid}")

    if set(indexed_messages) - set(receipts):
        raise ValueError("Indexed messages missing publication receipts")


def verify_public_archive(public):
    public = Path(public).resolve(strict=True)
    archive = public / "messages"
    index = load_index((archive / "index.json").read_bytes())
    indexed_messages = {}
    indexed_records = {}
    verified_media = {}
    tiff_needing_preview = set()

    def verify_attachment(attachment, origin, required_extension=None):
        path = attachment["path"]
        match = MEDIA_PATH.fullmatch(path)
        if match is None or match[2] not in FORMATS or (
            required_extension is not None and match[2] != required_extension
        ):
            raise ValueError(f"{origin}: invalid media path {path!r}")
        if path not in verified_media:
            asset = public / path
            if not asset.is_file() or asset.resolve() != asset:
                raise ValueError(f"{origin}: missing or unsafe media file {path}")
            with asset.open("rb") as media_file:
                sha256 = hashlib.file_digest(media_file, "sha256").hexdigest()
            if sha256 != match[1]:
                raise ValueError(f"{origin}: media hash mismatch for {path}")
            verified_media[path] = asset.stat().st_size
        size = attachment.get("size_bytes")
        if type(size) is not int or size != verified_media[path]:
            raise ValueError(f"{origin}: media size mismatch for {path}")
        return match[2]

    def verify_media(entries, origin):
        for message in entries:
            for attachment in message.get("media", []):
                extension = verify_attachment(attachment, origin)
                if "preview" in attachment:
                    if extension not in {".tif", ".tiff"}:
                        raise ValueError(f"{origin}: PNG companion requires a TIFF attachment")
                    verify_attachment(attachment["preview"], origin, required_extension=".png")
                elif extension in {".tif", ".tiff"}:
                    tiff_needing_preview.add(attachment["path"])

    for path in sorted(set(index) | {
        file.relative_to(archive).as_posix() for file in archive.glob("*/page-*.json")
    }):
        file = archive / path
        if not file.is_file() or file.resolve() != file:
            raise ValueError(f"Missing or unsafe archive page {path}")
        entries = page_messages(path, file.read_bytes())
        if path in index:
            if len(entries) != index[path]["count"]:
                raise ValueError(f"Incorrect message count for {path}")
            for message in entries:
                message_id = message["id"]
                if message_id in indexed_messages:
                    raise ValueError(f"Duplicate indexed message ID: {message_id}")
                indexed_messages[message_id] = path
                indexed_records[message_id] = message
        verify_media(entries, path)

    # Legacy detail links can still load a day file directly.
    for file in sorted(archive.glob("*.json")):
        if LEGACY_DAY.fullmatch(file.name):
            if file.resolve() != file:
                raise ValueError(f"Unsafe legacy archive file {file.name}")
            verify_media(read_json(file)["messages"], file.name)

    latest = read_json(public / "latest.json")
    if latest["total_messages"] != len(indexed_messages):
        raise ValueError("Latest feed message total differs from the archive index")
    for message in latest["messages"]:
        page = indexed_messages.get(message["id"])
        if page is None or message.get("archive_page") != page:
            raise ValueError(f"Invalid latest feed archive link for {message['id']}")
    verify_media(latest["messages"], "latest.json")
    passes_path = public / "passes.json"
    if passes_path.is_file():
        groups = read_json(passes_path)["passes"]
        if groups[:10] != latest.get("latest_passes"):
            raise ValueError("Dashboard and archive passes differ")
        grouped = {}
        for group in groups:
            if not group["items"]:
                raise ValueError("Empty archive pass")
            for item in group["items"]:
                if item["id"] in grouped:
                    raise ValueError("Repeated message in pass archive")
                grouped[item["id"]] = item["archive_page"]
        if grouped != indexed_messages:
            raise ValueError("Pass archive does not cover indexed messages")
    # Validate recovered media without modifying immutable pages.
    metadata_dir = public / "metadata"

    for file in sorted(metadata_dir.glob("msg-*.json")):
        extra = read_json(file)

        if not isinstance(extra, dict):
            raise ValueError(f"Invalid metadata: {file.name}")

        if "media" not in extra:
            continue

        media = extra["media"]

        if not isinstance(media, list):
            raise ValueError(f"Invalid recovered media: {file.name}")

        if not media:
            continue

        if file.resolve() != file:
            raise ValueError(f"Unsafe metadata path: {file.name}")

        mid = extra.get("id")
        original = indexed_records.get(mid)

        if original is None or file.stem != mid:
            raise ValueError(f"Unindexed media recovery: {file.name}")

        if extra.get("received_at") != original.get("received_at"):
            raise ValueError(f"Media reception mismatch: {mid}")

        if original.get("media"):
            raise ValueError(f"Recovered media replaces original: {mid}")

        if extra.get("telemetry", {}).get("type") != "satellite_media":
            raise ValueError(f"Invalid media telemetry: {mid}")

        limit = (
            8 if original.get("protocol") == "LRPT" else 4
        ) * 1024**2

        for item in media:
            extension = verify_attachment(item, file.name)

            if extension not in {".png", ".jpg", ".jpeg"}:
                raise ValueError(f"Unsupported recovered image: {mid}")

            if not 0 < item["size_bytes"] <= limit:
                raise ValueError(f"Recovered image exceeds limit: {mid}")

    preview_index = public / "media/previews.json"
    if preview_index.exists():
        if preview_index.resolve() != preview_index:
            raise ValueError("Unsafe media preview index")
        for original, preview in read_json(preview_index).items():
            if original not in verified_media or Path(original).suffix not in {".tif", ".tiff"}:
                raise ValueError(f"Unreferenced TIFF preview entry: {original}")
            verify_attachment(preview, "media/previews.json", required_extension=".png")
            tiff_needing_preview.discard(original)
    if tiff_needing_preview:
        raise ValueError(f"Missing TIFF previews: {', '.join(sorted(tiff_needing_preview))}")
    verify_publication_history(public, indexed_messages)

    return len(index), len(indexed_messages), len(verified_media)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public_directory", type=Path)
    args = parser.parse_args()
    try:
        pages, messages, media = verify_public_archive(args.public_directory)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Public archive validation failed: {error}\n")
    print(f"Verified {pages} indexed pages, {messages} messages and {media} media files.")


if __name__ == "__main__":
    main()
