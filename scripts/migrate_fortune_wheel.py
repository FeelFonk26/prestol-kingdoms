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
    table = Base.metadata.tables["fortune_wheel_state"]
    async with engine.begin() as connection:
        exists = await connection.run_sync(lambda sync: inspect(sync).has_table(table.name))
        if exists:
            print("fortune_wheel_state already exists; nothing to do")
        elif not apply:
            print("Pending: create fortune_wheel_state (account_id, last_free_spin_at). Pass --apply to execute.")
        else:
            await connection.run_sync(lambda sync: table.create(sync, checkfirst=True))
            print("Created fortune_wheel_state; existing characters and balances unchanged")
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.apply))
