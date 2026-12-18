import asyncio
import os
import secrets
from pathlib import Path

import httpx
import torch
import yaml
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from nimbus.agent.embeddings import EmbeddingModel

torch.set_num_threads(4)
settings = yaml.safe_load(Path("conf/model/default.yaml").read_text())
encoder = EmbeddingModel(settings["embedding"], settings["revision"])
lock = asyncio.Lock()


def authorize(authorization: str = Header()):
    expected = "Bearer " + os.environ["MODEL_GATEWAY_KEY"]
    if not secrets.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(401)


app = FastAPI(dependencies=[Depends(authorize)])


class Batch(BaseModel):
    model: str
    input: list[str] = Field(min_length=1, max_length=64)


@app.post("/v1/embeddings")
async def embed(batch: Batch):
    if batch.model != settings["embedding"]:
        raise HTTPException(400)
    async with lock:
        if all(item.startswith("passage: ") for item in batch.input):
            vectors = await asyncio.to_thread(encoder.embed_documents, [t[9:] for t in batch.input])
        elif len(batch.input) == 1 and batch.input[0].startswith("query: "):
            vectors = [await asyncio.to_thread(encoder.embed_query, batch.input[0][7:])]
        else:
            raise HTTPException(422, "Expected E5 query or passages")
    return {"data": [{"embedding": vec, "index": i} for i, vec in enumerate(vectors)]}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    if body.get("model") != settings["chat"]:
        raise HTTPException(400)
    body["reasoning_effort"] = "none"
    client = httpx.AsyncClient(timeout=90, trust_env=False)
    try:
        req = client.build_request("POST", "http://127.0.0.1:11434/v1/chat/completions", json=body)
        upstream = await client.send(req, stream=True)
    except Exception:
        await client.aclose()
        raise

    async def forward():
        try:
            async for data in upstream.aiter_bytes():
                yield data
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        forward(), status_code=upstream.status_code, media_type=upstream.headers.get("content-type")
    )
