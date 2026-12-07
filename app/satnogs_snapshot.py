"""Read a complete traversal of a SatNOGS JSON endpoint."""

import json
import logging
from urllib.parse import urljoin, urlsplit


logger = logging.getLogger(__name__)


def download_snapshot(session, url, key, *, timeout, equivalent=None):
    endpoint = urlsplit(url)
    visited = set()
    records = {}
    received_count = 0
    expected_count = None
    page_url = url

    while page_url:
        target = urlsplit(page_url)
        if (
            len(visited) >= 100 or page_url in visited or target.fragment
            or (target.scheme, target.netloc, target.path)
            != (endpoint.scheme, endpoint.netloc, endpoint.path)
        ):
            raise ValueError("Invalid SatNOGS pagination URL")
        visited.add(page_url)

        response = session.get(page_url, timeout=timeout, allow_redirects=False)
        response.raise_for_status()
        if response.status_code != 200 or "Content-Range" in response.headers:
            raise RuntimeError("Incomplete SatNOGS catalog response")
        payload = json.loads(response.text)
        link = response.links.get("next", {}).get("url")

        if isinstance(payload, list) and expected_count is None:
            page, next_page = payload, link
        elif isinstance(payload, dict) and {"count", "next", "results"} <= payload.keys():
            count = payload["count"]
            if type(count) is not int or count < 0:
                raise ValueError("Invalid SatNOGS count")
            if len(visited) == 1:
                expected_count = count
            if count != expected_count:
                raise ValueError("SatNOGS count changed during pagination")
            page, next_page = payload["results"], payload["next"]
            if link and (
                not isinstance(next_page, str) or not next_page
                or urljoin(page_url, link) != urljoin(page_url, next_page)
            ):
                raise ValueError("Conflicting SatNOGS pagination links")
        else:
            raise ValueError("Invalid SatNOGS catalog page")

        if next_page is not None and not isinstance(next_page, str):
            raise ValueError("Invalid SatNOGS next page")
        if not isinstance(page, list) or not page or not all(isinstance(row, dict) for row in page):
            raise ValueError("Empty or invalid SatNOGS catalog page")

        for record in page:
            identity = key(record)
            if identity in records:
                if equivalent is None:
                    raise ValueError("Duplicate record in SatNOGS pagination")
                if not equivalent(records[identity], record):
                    raise ValueError(f"Conflicting SatNOGS records for {identity}")
                continue
            records[identity] = record
        # Server counts describe raw response rows, including equivalent copies.
        received_count += len(page)
        if expected_count is not None and (
            received_count > expected_count or (next_page and received_count == expected_count)
        ):
            raise ValueError("Unexpected SatNOGS record count")
        page_url = urljoin(page_url, next_page) if next_page else None

    if expected_count is not None and received_count != expected_count:
        raise ValueError("Incomplete SatNOGS catalog record count")
    duplicates = received_count - len(records)
    if duplicates:
        logger.info("Coalesced %d equivalent SatNOGS rows from %s", duplicates, endpoint.path)
    return list(records.values()), expected_count is not None
