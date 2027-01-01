"""Run one synthetic ticket twice through FastAPI without a server or credentials."""

import asyncio
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app.main import FIXTURES, create_app


async def main():
    ticket = json.loads((FIXTURES / "ticket.json").read_bytes())
    with TemporaryDirectory() as tmp:
        app = create_app(mode="replay", database=Path(tmp) / "demo.sqlite3")
        logging.getLogger("dhaba.triage").setLevel(logging.WARNING)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://demo"
        ) as client:
            first = await client.post("/triage", json=ticket)
            first.raise_for_status()
            print("POST /triage:", first.headers["X-Inference"])
            print(json.dumps(first.json(), indent=2, ensure_ascii=False))

            retry = await client.post("/triage", json=ticket)
            retry.raise_for_status()
            if (
                first.headers["X-Inference"] != "synthetic"
                or retry.headers["X-Inference"] != "stored"
                or retry.json() != first.json()
            ):
                raise RuntimeError("The example did not replay the stored decision")
            print("Retry: stored decision returned unchanged.")


if __name__ == "__main__":
    asyncio.run(main())
