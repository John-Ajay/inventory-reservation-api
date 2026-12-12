# Inventory Reservation API

Reserve the last item in stock safely when two customers check out at the same time. Use this FastAPI and PostgreSQL service from an online store or order system to hold stock, confirm it after payment, or release it when a checkout is abandoned.

## Run the checkout demo

```sh
docker compose up --build --wait
python examples/checkout_demo.py
```

The demo adds a fresh test SKU with one item and sends two requests in parallel. One receives a hold and the other receives `409 Conflict`. It waits for the hold to expire, makes a new reservation, and confirms it twice to verify that stock is deducted once.

Open [Swagger UI](http://127.0.0.1:8000/docs) and use **Authorize** with `local-demo-key` to explore the API. The development key applies to the local Docker setup only.

## Routes

| Request | What it does |
| --- | --- |
| `PUT /stock/{sku}` | Sets the physical stock count. Send `{"on_hand": 1}`. |
| `GET /stock/{sku}` | Reports physical stock, active holds, and available quantity. |
| `POST /reservations` | Creates a hold. Send `{"sku": "TEE-BLACK-M", "quantity": 1, "hold_seconds": 300}` and a unique `Idempotency-Key` header. |
| `GET /reservations/{id}` | Returns the hold state and expiry time. |
| `POST /reservations/{id}/confirm` | Converts an active hold into a sale and deducts physical stock once. |
| `POST /reservations/{id}/cancel` | Releases an active hold. |
| `GET /healthz` | Checks that the database schema is reachable. |

Send `X-API-Key` with all inventory and reservation requests. Call the API from your server and keep its key there. Checkouts default to a five-minute hold. A new reservation returns `201`, while a retry with the same key and same request returns `200` with the original reservation ID. Reusing a key for a different request returns `409`. Save the reservation ID with the order, then call **confirm** after payment or **cancel** when the checkout is abandoned. An expired reservation cannot be confirmed.

## Concurrency and expiry

Each write locks the SKU row and runs in a PostgreSQL transaction. Both simultaneous checkouts therefore calculate availability in sequence, using the physical count minus active holds. An expired hold stops counting toward availability as soon as its database timestamp passes. Repeated confirmation or cancellation returns the stored outcome without making the change again.

The service manages a single store and one SKU per reservation. It uses a shared server-side API key and keeps reservation history in PostgreSQL.

## Deploy on Vercel

Create a FastAPI project from this repository and connect a PostgreSQL database. Set `DATABASE_URL` (or use the provider’s injected `POSTGRES_URL`) and a randomly generated `INVENTORY_API_KEY` in the production environment. Run `python -m inventory.migrate` once against that database, then deploy. Verify `/healthz` before routing a checkout integration to it.

## Develop

```sh
python -m pip install -r requirements.txt httpx2
python -m inventory.migrate
python -m uvicorn app:app
python -m unittest discover -s tests -v
```

Set `DATABASE_URL` and `INVENTORY_API_KEY` to run outside Docker. Set `TEST_DATABASE_URL` to run the PostgreSQL tests. The tests create and drop their own schema, so the test role needs permission to create a schema in that database.
