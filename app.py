import os
from datetime import datetime
from secrets import compare_digest
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from inventory.store import Inventory, InventoryError


Sku = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9][A-Z0-9_.-]{0,63}$")]
Quantity = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
HoldSeconds = Annotated[int, Field(strict=True, ge=1, le=900)]
IdempotencyKey = Annotated[str, Header(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


class StockInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on_hand: Annotated[int, Field(strict=True, ge=0, le=1_000_000)]


class HoldInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: Sku
    quantity: Quantity
    hold_seconds: HoldSeconds = 300


class Stock(BaseModel):
    sku: str
    on_hand: int
    held: int
    available: int


class Reservation(BaseModel):
    id: UUID
    sku: str
    quantity: int
    status: Literal["held", "confirmed", "cancelled", "expired"]
    expires_at: datetime


def create_app(dsn: str | None = None, api_key: str | None = None) -> FastAPI:
    inventory = Inventory(dsn)
    application = FastAPI(
        title="Inventory Reservation API",
        version="0.1.0",
        description="Hold stock during checkout, then confirm or release it.",
    )

    def authorize(provided: Annotated[str | None, Depends(key_header)]):
        expected = api_key or os.getenv("INVENTORY_API_KEY")
        if not expected:
            raise HTTPException(503, "API authentication is not configured.")
        if provided is None or not compare_digest(provided.encode(), expected.encode()):
            raise HTTPException(401, "A valid API key is required.")

    api = APIRouter(dependencies=[Depends(authorize)])

    @application.exception_handler(InventoryError)
    async def inventory_error(_request: Request, error: InventoryError):
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @application.exception_handler(psycopg.OperationalError)
    @application.exception_handler(psycopg.errors.UndefinedTable)
    async def database_error(_request: Request, _error: psycopg.Error):
        return JSONResponse(status_code=503, content={"detail": "Inventory database unavailable."})

    @application.get("/")
    def index():
        return {"service": "Inventory Reservation API", "docs": "/docs", "health": "/healthz"}

    @application.get("/healthz")
    def health():
        inventory.health()
        return {"status": "ok"}

    @api.put("/stock/{sku}", response_model=Stock)
    def set_stock(sku: Sku, body: StockInput):
        return inventory.set_stock(sku, body.on_hand)

    @api.get("/stock/{sku}", response_model=Stock)
    def read_stock(sku: Sku):
        return inventory.stock(sku)

    @api.post("/reservations", response_model=Reservation, status_code=201,
              responses={200: {"model": Reservation, "description": "Existing reservation"},
                         409: {"description": "Insufficient stock or idempotency conflict"}})
    def reserve(body: HoldInput, idempotency_key: IdempotencyKey, response: Response):
        result, created = inventory.reserve(
            body.sku, body.quantity, body.hold_seconds, idempotency_key
        )
        response.status_code = 201 if created else 200
        response.headers["Location"] = f"/reservations/{result['id']}"
        return result

    @api.get("/reservations/{reservation_id}", response_model=Reservation)
    def read_reservation(reservation_id: UUID):
        return inventory.get(reservation_id)

    @api.post("/reservations/{reservation_id}/confirm", response_model=Reservation)
    def confirm(reservation_id: UUID):
        return inventory.transition(reservation_id, "confirmed")

    @api.post("/reservations/{reservation_id}/cancel", response_model=Reservation)
    def cancel(reservation_id: UUID):
        return inventory.transition(reservation_id, "cancelled")

    application.include_router(api)
    return application


app = create_app()
