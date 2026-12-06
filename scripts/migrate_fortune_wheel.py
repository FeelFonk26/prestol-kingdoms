"""Add the isolated fortune-wheel cooldown table to an existing shared world.

Run after backing up and before deploying the wheel-enabled API:
  python -m scripts.migrate_fortune_wheel --apply

Without --apply, prints the pending change without touching the database.
Never runs Base.metadata.create_all() on the existing world.
"""
import argparse
import asyncio
from sqlalchemy import inspect
from core.database import engine, Base
from database.models import user, base, army, market, battle, group, platform_identity


async def main(apply: bool):
    tables = [Base.metadata.tables[name] for name in ("fortune_wheel_state", "daily_streak_state")]
    async with engine.begin() as connection:
        for table in tables:
            exists = await connection.run_sync(lambda sync: inspect(sync).has_table(table.name))
            if exists:
                print(table.name + " already exists; nothing to do")
            elif not apply:
                print("Pending: create " + table.name + ". Pass --apply to execute.")
            else:
                await connection.run_sync(lambda sync: table.create(sync, checkfirst=True))
                print("Created " + table.name + "; existing characters and balances unchanged")
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.apply))
