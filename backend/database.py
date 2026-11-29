"""Run python -m backend.database to create the local invoice database."""

import os
from pathlib import Path
from sqlite3 import Connection

from sqlalchemy import URL, Engine, create_engine, event, inspect, text
from sqlalchemy.pool import ConnectionPoolEntry

from .models import Base


DATABASE_PATH = Path(
    os.environ.get("DATABASE_PATH") or Path(__file__).resolve().with_name("invoices.sqlite3")
)
# the input pack (invoice PDFs, PO workbook, contract rules); DATA_DIR overrides it (e.g. in Docker)
DATA_DIR = Path(os.environ.get("DATA_DIR") or Path(__file__).resolve().parents[1] / "data")
engine = create_engine(URL.create("sqlite", database=str(DATABASE_PATH)))


@event.listens_for(engine, "connect")
def enable_foreign_keys(connection: Connection, _record: ConnectionPoolEntry) -> None:
    connection.execute("PRAGMA foreign_keys = ON").close()


def create_schema(target: Engine = engine) -> None:
    """Create missing tables, then add new nullable columns to existing tables.

    ``create_all`` skips tables that already exist, so columns added to a model
    later (e.g. ``invoice.vendor_note``) would otherwise never reach the file.
    """
    Base.metadata.create_all(target)
    existing = inspect(target)
    with target.begin() as connection:
        for table in Base.metadata.sorted_tables:
            have = {column["name"] for column in existing.get_columns(table.name)}
            for column in table.columns:
                if column.name not in have and column.nullable:
                    column_type = column.type.compile(target.dialect)
                    connection.execute(
                        text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {column_type}')
                    )


if __name__ == "__main__":
    create_schema()
    print(f"Database ready at {DATABASE_PATH}")
