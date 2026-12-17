"""Verify the archive and media files that will be shipped to GitHub Pages."""

import argparse
import hashlib
from pathlib import Path
import re

from app.public_export import FORMATS
from app.public_publish import load_index, page_messages, read_json


MEDIA_PATH = re.compile(r"media/([a-f0-9]{64})(\.[a-z0-9]+)")
LEGACY_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\.json")


def verify_public_archive(public):
    public = Path(public).resolve(strict=True)
    archive = public / "messages"
    index = load_index((archive / "index.json").read_bytes())
    indexed_messages = {}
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
