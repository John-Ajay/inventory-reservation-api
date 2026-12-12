import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app import create_app


KEY = "checkout-test-key"
SCHEMA = Path(__file__).resolve().parents[1] / "inventory" / "schema.sql"


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(create_app(api_key=KEY))
        self.addCleanup(self.client.close)

    def test_inventory_routes_require_valid_api_key(self):
        self.assertEqual(self.client.put("/stock/TEE", json={"on_hand": 1}).status_code, 401)
        self.assertEqual(self.client.get("/stock/TEE", headers={"X-API-Key": "wrong"}).status_code, 401)
        self.assertEqual(self.client.get("/docs").status_code, 200)

    def test_validation_rejects_negative_stock_zero_holds_and_invalid_sku(self):
        headers = {"X-API-Key": KEY, "Idempotency-Key": "test-1"}
        self.assertEqual(self.client.put("/stock/TEE", json={"on_hand": -1}, headers=headers).status_code, 422)
        self.assertEqual(self.client.put("/stock/lower", json={"on_hand": 1}, headers=headers).status_code, 422)
        self.assertEqual(self.client.post("/reservations", json={"sku": "TEE", "quantity": 0},
                                          headers=headers).status_code, 422)


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "set TEST_DATABASE_URL for PostgreSQL tests")
class InventoryIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root_dsn = os.environ["TEST_DATABASE_URL"]
        name = "test_" + uuid4().hex
        identifier = sql.Identifier(name)
        with psycopg.connect(root_dsn) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))

        def drop_schema():
            with psycopg.connect(root_dsn) as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(identifier))

        cls.addClassCleanup(drop_schema)
        cls.dsn = make_conninfo(root_dsn, options=f"-c search_path={name}")
        with psycopg.connect(cls.dsn) as connection:
            connection.execute(SCHEMA.read_text(encoding="utf-8"))

    def setUp(self):
        with psycopg.connect(self.dsn) as connection:
            connection.execute("TRUNCATE inventory_reservations, inventory_stock")
        self.client = TestClient(create_app(dsn=self.dsn, api_key=KEY), headers={"X-API-Key": KEY})
        self.addCleanup(self.client.close)
        self.assertEqual(self.seed("TEE", 1).status_code, 200)

    def seed(self, sku, on_hand):
        return self.client.put(f"/stock/{sku}", json={"on_hand": on_hand})

    def reserve(self, key, sku="TEE", quantity=1):
        return self.client.post("/reservations", json={"sku": sku, "quantity": quantity},
                                headers={"Idempotency-Key": key})

    def race(self, keys):
        ready = Barrier(2)

        def buy(key):
            ready.wait(timeout=5)
            with TestClient(create_app(dsn=self.dsn, api_key=KEY), headers={"X-API-Key": KEY}) as client:
                return client.post("/reservations", json={"sku": "TEE", "quantity": 1},
                                   headers={"Idempotency-Key": key})

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(buy, keys))

    def stock(self):
        return self.client.get("/stock/TEE").json()

    def test_last_item_can_only_be_held_once(self):
        outcomes = self.race(["first", "second"])
        self.assertEqual(sorted(response.status_code for response in outcomes), [201, 409])
        self.assertEqual(self.stock()["available"], 0)
        self.assertEqual(self.stock()["held"], 1)

    def test_parallel_retries_return_the_same_hold(self):
        outcomes = self.race(["same", "same"])
        self.assertEqual(sorted(response.status_code for response in outcomes), [200, 201])
        self.assertEqual(outcomes[0].json()["id"], outcomes[1].json()["id"])
        self.assertEqual(self.stock()["held"], 1)

    def test_key_reuse_with_different_payload_is_a_conflict(self):
        self.assertEqual(self.reserve("same").status_code, 201)
        self.assertEqual(self.seed("CAP", 1).status_code, 200)
        self.assertEqual(self.reserve("same", sku="CAP").status_code, 409)

    def test_confirm_is_idempotent_and_deducts_physical_stock(self):
        record = self.reserve("order").json()
        path = f"/reservations/{record['id']}/confirm"
        for _ in range(2):
            response = self.client.post(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "confirmed")
        self.assertEqual(self.stock(), {"sku": "TEE", "on_hand": 0, "held": 0, "available": 0})
        self.assertEqual(self.client.post(path.replace("/confirm", "/cancel")).status_code, 409)

    def test_expired_hold_releases_stock_and_cannot_be_confirmed(self):
        response = self.reserve("expired")
        record = response.json()
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                "UPDATE inventory_reservations SET expires_at = now() - interval '1 second' WHERE id = %s",
                (record["id"],),
            )
        location = response.headers["Location"]
        self.assertEqual(self.client.get(location).json()["status"], "expired")
        self.assertEqual(self.client.post(location + "/confirm").status_code, 409)
        self.assertEqual(self.reserve("expired").json()["id"], record["id"])
        self.assertEqual(self.reserve("replacement").status_code, 201)

    def test_cancel_releases_hold_and_stock_cannot_be_lowered_under_activity(self):
        response = self.reserve("order")
        self.assertEqual(self.seed("TEE", 0).status_code, 409)
        path = response.headers["Location"] + "/cancel"
        for _ in range(2):
            self.assertEqual(self.client.post(path).json()["status"], "cancelled")
        self.assertEqual(self.seed("TEE", 0).status_code, 200)
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok"})


if __name__ == "__main__":
    unittest.main()
