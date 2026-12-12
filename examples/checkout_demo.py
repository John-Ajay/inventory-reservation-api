"""Exercise checkout against a live HTTP API using a unique demo SKU."""

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    base = parser.parse_args().url.rstrip("/")
    key = os.getenv("INVENTORY_API_KEY")
    if not key and base != "http://127.0.0.1:8000":
        parser.error("Set INVENTORY_API_KEY for a non-default API URL.")

    def request(method, path, body=None, idem=None):
        headers = {"X-API-Key": key or "local-demo-key"}
        if idem is not None:
            headers["Idempotency-Key"] = idem
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = Request(base + path, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=20) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    sku = "DEMO-" + uuid4().hex[:12].upper()
    stock_url = "/stock/" + sku
    status, stock = request("PUT", stock_url, {"on_hand": 1})
    assert status == 200 and stock["available"] == 1, (status, stock)
    payload = {"sku": sku, "quantity": 1, "hold_seconds": 8}

    def hold(_):
        return request("POST", "/reservations", payload, uuid4().hex)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(hold, range(2)))
    assert sorted(code for code, _ in outcomes) == [201, 409], outcomes
    _, winner = next(item for item in outcomes if item[0] == 201)
    print("Two buyers, one item: one hold created, one request rejected (409).")

    deadline = monotonic() + 15
    while monotonic() < deadline:
        status, stock = request("GET", stock_url)
        assert status == 200, (status, stock)
        if stock["available"] == 1:
            break
        sleep(0.25)
    else:
        raise AssertionError("Stock did not become available after the hold expired.")
    status, original = request("GET", f"/reservations/{winner['id']}")
    assert status == 200 and original["status"] == "expired", (status, original)
    print("The first reservation expired and stock became available again.")

    idem = uuid4().hex
    status, replacement = request("POST", "/reservations", {"sku": sku, "quantity": 1}, idem)
    assert status == 201, (status, replacement)
    status, replay = request("POST", "/reservations", {"sku": sku, "quantity": 1}, idem)
    assert status == 200 and replay["id"] == replacement["id"], (status, replay)
    path = f"/reservations/{replacement['id']}/confirm"
    for _ in range(2):
        status, record = request("POST", path)
        assert status == 200 and record["status"] == "confirmed", (status, record)
    status, stock = request("GET", stock_url)
    assert status == 200 and stock["on_hand"] == 0 and stock["held"] == 0, (status, stock)
    print("A second buyer reserved and confirmed the item. Retries did not double-count.")


if __name__ == "__main__":
    main()
