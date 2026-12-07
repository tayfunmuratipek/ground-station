"""Read a complete traversal of a SatNOGS JSON endpoint."""

import json
from urllib.parse import urljoin, urlsplit


def download_snapshot(session, url, key, *, timeout):
    endpoint = urlsplit(url)
    visited = set()
    records = []
    keys = set()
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
            if identity in keys:
                raise ValueError("Duplicate record in SatNOGS pagination")
            keys.add(identity)
        records.extend(page)
        if expected_count is not None and (
            len(records) > expected_count or (next_page and len(records) == expected_count)
        ):
            raise ValueError("Unexpected SatNOGS record count")
        page_url = urljoin(page_url, next_page) if next_page else None

    if expected_count is not None and len(records) != expected_count:
        raise ValueError("Incomplete SatNOGS catalog record count")
    return records, expected_count is not None
