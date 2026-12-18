import argparse
import asyncio
import json
import os
import time
from uuid import uuid4

import httpx


def headers(user, key=None):
    token = os.environ[f"NIMBUS_TOKEN_{user.upper()}"]
    h = {"Authorization": f"Bearer {token}"}
    if key:
        h["Idempotency-Key"] = key
    return h


async def chat(client, user, dialog, text, key=None, display=False):
    begin = time.perf_counter()
    result = {"text": "", "ttft_ms": None, "state": "interrupted"}
    async with client.stream(
        "POST",
        "/chat",
        headers=headers(user, key or str(uuid4())),
        json={"dialog": dialog, "text": text},
    ) as res:
        res.raise_for_status()
        async for line in res.aiter_lines():
            if line.startswith("event: "):
                event = line[7:]
            if not line.startswith("data: "):
                continue
            data = json.loads(line[6:])
            if event == "text":
                if data.strip() and result["ttft_ms"] is None:
                    result["ttft_ms"] = round((time.perf_counter() - begin) * 1000, 2)
                result["text"] += data
                if display:
                    print(data, end="", flush=True)
            elif event == "proposal":
                result["proposal"] = data
            else:
                result.update(data)
            if display and event != "text":
                print("\n", event, data)
    result["duration_ms"] = round((time.perf_counter() - begin) * 1000, 2)
    return result


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command", choices=["chat", "remember", "forget", "recall", "confirm", "history", "trace"]
    )
    parser.add_argument("target")
    parser.add_argument("value", nargs="?")
    parser.add_argument("--user", default="alice")
    parser.add_argument("--key")
    args = parser.parse_args()
    action, name, value = args.command, args.target, args.value
    if action in ("chat", "confirm", "remember") and not value:
        parser.error("Provide a message, proposal ID or fact")
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", timeout=90) as client:
        if action == "chat":
            await chat(client, args.user, name, value, args.key, True)
            return
        method, path, body = {
            "remember": ("PUT", "/memory/", {"value": value}),
            "recall": ("GET", "/memory/", None),
            "forget": ("DELETE", "/memory/", None),
            "trace": ("GET", "/requests/", None),
            "history": ("GET", "/dialogs/", None),
            "confirm": ("POST", "/confirm", {"dialog": name, "proposal_id": value}),
        }[action]
        url = path if action == "confirm" else path + name
        key = args.key or (value if action == "confirm" else None)
        res = await client.request(method, url, json=body, headers=headers(args.user, key))
        print(json.dumps(res.json(), ensure_ascii=False, indent=2))
        res.raise_for_status()


if __name__ == "__main__":
    asyncio.run(main())
