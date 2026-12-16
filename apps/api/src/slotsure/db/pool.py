import os

import psycopg
import psycopg_pool


def _database_url(database_url: str | None = None) -> str:
    # Prefer an explicit URL, otherwise read the current environment setting.
    resolved_url = database_url or os.environ.get("DATABASE_URL")
    if not resolved_url:
        raise RuntimeError("DATABASE_URL is not set")
    return resolved_url


# Get a connection (opens a single connection to the database)
def get_connection(database_url: str | None = None):
    # Create a new database connection with autocommit enabled.
    return psycopg.connect(_database_url(database_url), autocommit=True)


# Create a synchronous connection pool
def create_pool(database_url: str | None = None):
    # Initialize a connection pool for efficient database connection management.
    return psycopg_pool.ConnectionPool(
        _database_url(database_url),
        kwargs={"autocommit": True},
    )