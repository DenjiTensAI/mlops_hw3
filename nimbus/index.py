import asyncio
import sys

from nimbus.agent.resources import resources
from nimbus.agent.retrieval import index_corpus, rebuild


async def main():
    async with resources() as (pool, _, models):
        if "memory" in sys.argv:
            await rebuild(pool, models)
        else:
            print("Indexed chunks:", await index_corpus(pool, models))


if __name__ == "__main__":
    asyncio.run(main())
