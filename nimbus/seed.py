import asyncio
import json
import sys

from sqlalchemy import text

from nimbus.storage.db import create_db_engine

QUERIES = {
    "accounts": """
        INSERT INTO domain.accounts (
            tenant_id,
            name,
            plan,
            region,
            storage_used_gib,
            storage_limit_gib
        )
        VALUES (
            :tenant_id,
            :name,
            :plan,
            :region,
            :storage_used_gib,
            :storage_limit_gib
        )
        ON CONFLICT (tenant_id) DO UPDATE SET
            name = EXCLUDED.name,
            plan = EXCLUDED.plan,
            region = EXCLUDED.region,
            storage_used_gib = EXCLUDED.storage_used_gib,
            storage_limit_gib = EXCLUDED.storage_limit_gib
    """,
    "identities": """
        INSERT INTO domain.identities (user_id, tenant_id, role)
        VALUES (:user_id, :tenant_id, :role)
        ON CONFLICT (user_id) DO UPDATE SET
            tenant_id = EXCLUDED.tenant_id,
            role = EXCLUDED.role
    """,
    "service_statuses": """
        INSERT INTO domain.service_statuses (
            service_id, region, status, incident_id, description
        )
        VALUES (
            :service_id, :region, :status, :incident_id, :description
        )
        ON CONFLICT (service_id, region) DO UPDATE SET
            status = EXCLUDED.status,
            incident_id = EXCLUDED.incident_id,
            description = EXCLUDED.description
    """,
    "tickets": """
        INSERT INTO domain.tickets (
            ticket_id, user_id, tenant_id, service_id,
            subject, description, priority, status
        )
        VALUES (
            :ticket_id, :user_id, :tenant_id, :service_id,
            :subject, :description, :priority, :status
        )
        ON CONFLICT (ticket_id) DO NOTHING
    """,
}


async def main() -> None:
    data = json.load(sys.stdin)

    if data["schema_version"] != 1:
        raise ValueError("Unsupported schema version")

    engine = create_db_engine()

    try:
        async with engine.begin() as conn:
            for name, sql in QUERIES.items():
                rows = data[name]

                if rows:
                    await conn.execute(text(sql), rows)

    finally:
        await engine.dispose()

    print("NimbusDesk seed complete")


if __name__ == "__main__":
    asyncio.run(main())
