from pathlib import Path

from .store import Inventory


def main():
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with Inventory().connect() as connection:
        connection.execute(schema)
    print("Inventory schema is ready")


if __name__ == "__main__":
    main()
