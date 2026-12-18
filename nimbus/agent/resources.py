import json
import os
from contextlib import asynccontextmanager

import asyncpg
import httpx

from nimbus.agent.config import cfg


async def setup_connection(conn):
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


class Models:
    def __init__(self, http):
        self.http = http
        self.base = os.getenv("MODEL_URL", "http://host.docker.internal:11435/v1").rstrip("/")
        self.headers = {"Authorization": "Bearer " + os.environ["MODEL_GATEWAY_KEY"]}

    async def embed(self, texts, query=False):
        prefix = "query: " if query else "passage: "
        payload = {"model": cfg.model.embedding, "input": [prefix + t for t in texts]}
        res = await self.http.post(self.base + "/embeddings", headers=self.headers, json=payload)
        res.raise_for_status()
        vectors = [r["embedding"] for r in sorted(res.json()["data"], key=lambda r: r["index"])]
        if len(vectors) != len(texts) or any(len(v) != cfg.model.dimensions for v in vectors):
            raise ValueError("Invalid embeddings")
        return vectors

    def payload(self, messages, limit):
        return {
            "model": cfg.model.chat,
            "messages": messages,
            "temperature": cfg.model.temperature,
            "max_tokens": limit,
        }

    async def plan(self, messages, tools):
        body = self.payload(messages, cfg.model.planning_tokens)
        body["tools"] = tools
        res = await self.http.post(self.base + "/chat/completions", headers=self.headers, json=body)
        res.raise_for_status()
        return res.json()["choices"][0]["message"].get("tool_calls") or []

    async def stream(self, messages):
        body = self.payload(messages, cfg.model.answer_tokens)
        body["stream"] = True
        async with self.http.stream(
            "POST", self.base + "/chat/completions", headers=self.headers, json=body
        ) as res:
            res.raise_for_status()
            async for line in res.aiter_lines():
                if line == "data: [DONE]":
                    return
                if line.startswith("data: "):
                    choices = json.loads(line[6:])["choices"]
                    if choices:
                        if choices[0].get("finish_reason") == "length":
                            raise ValueError("Truncated answer")
                        token = choices[0]["delta"].get("content")
                        if token:
                            yield token
        raise ValueError("Interrupted model stream")


@asynccontextmanager
async def resources():
    pool = await asyncpg.create_pool(
        host=os.environ["POSTGRES_HOST"],
        user=os.environ["POSTGRES_USER"],
        database=os.environ["POSTGRES_DB"],
        password=os.environ["POSTGRES_PASSWORD"],
        min_size=1,
        max_size=12,
        command_timeout=10,
        init=setup_connection,
    )
    try:
        async with httpx.AsyncClient(timeout=cfg.runtime.deadline, trust_env=False) as http:
            yield pool, http, Models(http)
    finally:
        await pool.close()
