import os

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def create_db_engine() -> AsyncEngine:
    url = URL.create(
        "postgresql+asyncpg",
        host=os.environ["POSTGRES_HOST"],
        port=5432,
        username=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        database=os.environ["POSTGRES_DB"],
    )

    return create_async_engine(
        url,
        pool_pre_ping=True,
    )
