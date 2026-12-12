import os
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row


class InventoryError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def database_url() -> str:
    dsn = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
    if not dsn:
        raise InventoryError(503, "Database is not configured.")
    return dsn


def stock_view(sku: str, on_hand: int, held: int) -> dict:
    return {"sku": sku, "on_hand": on_hand, "held": held, "available": on_hand - held}


def reservation_view(row: dict, now: datetime) -> dict:
    state = row["state"]
    if state == "held" and row["expires_at"] <= now:
        state = "expired"
    return {
        "id": row["id"],
        "sku": row["sku"],
        "quantity": row["quantity"],
        "status": state,
        "expires_at": row["expires_at"],
    }


class Inventory:
    def __init__(self, dsn: str | None = None):
        self.dsn = dsn

    def connect(self):
        return psycopg.connect(self.dsn or database_url(), row_factory=dict_row, connect_timeout=5)

    def health(self):
        with self.connect() as connection:
            connection.execute("SELECT 1 FROM inventory_stock LIMIT 0")
            connection.execute("SELECT 1 FROM inventory_reservations LIMIT 0")

    def stock(self, sku: str) -> dict:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT stock.on_hand, COALESCE(SUM(holds.quantity), 0) AS held
                FROM inventory_stock AS stock
                LEFT JOIN inventory_reservations AS holds
                    ON holds.sku = stock.sku AND holds.state = 'held'
                    AND holds.expires_at > statement_timestamp()
                WHERE stock.sku = %s
                GROUP BY stock.sku, stock.on_hand
                """,
                (sku,),
            ).fetchone()
        if row is None:
            raise InventoryError(404, "SKU not found.")
        return stock_view(sku, row["on_hand"], row["held"])

    def set_stock(self, sku: str, on_hand: int) -> dict:
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO inventory_stock (sku, on_hand) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (sku, on_hand),
            )
            self._lock_stock(connection, sku)
            held = self._held(connection, sku, self._time(connection))
            if on_hand < held:
                raise InventoryError(409, "Stock cannot be set below the quantity on hold.")
            connection.execute(
                "UPDATE inventory_stock SET on_hand = %s WHERE sku = %s", (on_hand, sku)
            )
        return stock_view(sku, on_hand, held)

    def reserve(self, sku: str, quantity: int, seconds: int, key: str) -> tuple[dict, bool]:
        with self.connect() as connection:
            on_hand = self._lock_stock(connection, sku)
            now = self._time(connection)
            row = self._by_key(connection, key)
            if row is not None:
                return self._check_replay(row, sku, quantity, seconds, now), False
            if quantity > on_hand - self._held(connection, sku, now):
                raise InventoryError(409, "Insufficient available stock.")
            row = connection.execute(
                """
                INSERT INTO inventory_reservations
                    (id, sku, quantity, hold_seconds, idempotency_key, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING *
                """,
                (uuid4(), sku, quantity, seconds, key, now + timedelta(seconds=seconds)),
            ).fetchone()
            if row is None:
                row = self._by_key(connection, key)
                return self._check_replay(row, sku, quantity, seconds, now), False
            return reservation_view(row, now), True

    def get(self, reservation_id: UUID) -> dict:
        with self.connect() as connection:
            row = self._by_id(connection, reservation_id)
            return reservation_view(row, self._time(connection))

    def transition(self, reservation_id: UUID, target: str) -> dict:
        with self.connect() as connection:
            sku = self._by_id(connection, reservation_id)["sku"]
            self._lock_stock(connection, sku)
            row = self._by_id(connection, reservation_id)
            now = self._time(connection)
            view = reservation_view(row, now)
            if view["status"] == target:
                return view
            if view["status"] != "held":
                raise InventoryError(409, f"Reservation is {view['status']}.")
            if target == "confirmed":
                connection.execute(
                    "UPDATE inventory_stock SET on_hand = on_hand - %s WHERE sku = %s",
                    (row["quantity"], sku),
                )
            connection.execute(
                "UPDATE inventory_reservations SET state = %s WHERE id = %s",
                (target, reservation_id),
            )
            view["status"] = target
            return view

    @staticmethod
    def _time(connection) -> datetime:
        return connection.execute("SELECT clock_timestamp() AS now").fetchone()["now"]

    @staticmethod
    def _lock_stock(connection, sku: str) -> int:
        row = connection.execute(
            "SELECT on_hand FROM inventory_stock WHERE sku = %s FOR UPDATE", (sku,)
        ).fetchone()
        if row is None:
            raise InventoryError(404, "SKU not found.")
        return row["on_hand"]

    @staticmethod
    def _held(connection, sku: str, now: datetime) -> int:
        return connection.execute(
            """
            SELECT COALESCE(SUM(quantity), 0) AS held FROM inventory_reservations
            WHERE sku = %s AND state = 'held' AND expires_at > %s
            """,
            (sku, now),
        ).fetchone()["held"]

    @staticmethod
    def _by_key(connection, key: str) -> dict | None:
        return connection.execute(
            "SELECT * FROM inventory_reservations WHERE idempotency_key = %s", (key,)
        ).fetchone()

    @staticmethod
    def _by_id(connection, reservation_id: UUID) -> dict:
        row = connection.execute(
            "SELECT * FROM inventory_reservations WHERE id = %s", (reservation_id,)
        ).fetchone()
        if row is None:
            raise InventoryError(404, "Reservation not found.")
        return row

    @staticmethod
    def _check_replay(row: dict, sku: str, quantity: int, seconds: int, now: datetime) -> dict:
        if (row["sku"], row["quantity"], row["hold_seconds"]) != (sku, quantity, seconds):
            raise InventoryError(409, "Idempotency key already used with different request data.")
        return reservation_view(row, now)
