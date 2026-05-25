import asyncio
import aiohttp
import time
import statistics

URL = "http://127.0.0.1:8000/chat"

async def call(session, i):
    t0 = time.time()

    async with session.post(
        URL,
        json={"message": "搜索Python最新版本"}
    ) as r:
        data = await r.json()
        t1 = time.time()

    return {
        "latency": t1 - t0,
        "answer": data.get("answer"),
        "raw": data
    }

async def main(n=5):
    async with aiohttp.ClientSession() as session:
        results = await asyncio.gather(*[call(session, i) for i in range(n)])

    latencies = [r["latency"] for r in results]

    print("avg:", statistics.mean(latencies))
    print("p95:", sorted(latencies)[int(n*0.95)-1])
    print("min:", min(latencies))
    print("max:", max(latencies))

asyncio.run(main())