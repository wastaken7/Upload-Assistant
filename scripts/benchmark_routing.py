"""Offline multi-tracker benchmark. Run from the revision under test, with --legacy before routing existed."""

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from torf import Torrent

sys.path.insert(0, str(Path.cwd()))
from src.clients import Clients
from src.meta import Meta


async def measure(args, root, schema):
    release = root / "Orbit.mkv"
    release.write_bytes(b"test" * 262144)
    meta = Meta(path=str(release), filelist=[str(release)], uuid="run", base_dir=str(root), category="MOVIE")
    directory = root / "tmp" / meta.uuid
    directory.mkdir(parents=True)
    torrent = Torrent(path=release, private=True)
    torrent.generate(threads=1)
    trackers = ["ONE", "TWO", "THREE", "FOUR"]
    payloads = {}
    for tracker in trackers:
        torrent.metainfo["info"]["source"] = tracker
        payloads[torrent.infohash] = torrent.dump()
        torrent.write(directory / f"[{tracker}{'_cross' if tracker == 'FOUR' else ''}].torrent")
    named = {"torrent_client": "qbit", "qui_proxy_url": "https://mock.invalid/legacy", "local_path": str(root), "remote_path": "/media"}
    config = {"DEFAULT": {"default_torrent_client": "mock"}, "TRACKERS": {name: {} for name in trackers}, "TORRENT_CLIENTS": {"mock": named}}
    if not args.legacy:
        config["TORRENT_ROUTING"] = {
            "enabled": True,
            "url": "https://mock.invalid",
            "api_key": "fixture" + root.name,
            "instances": {"qui:1": {"types": {"MOVIE": {}}, "defaults": {"local_path": str(root), "remote_path": "/media"}}},
        }
        if args.shared:
            config["TORRENT_ROUTING"]["instances"]["qui:2"] = {"types": {"TV": {}}, "defaults": {"local_path": str(root), "remote_path": "/media"}}
        elif args.two:
            config["TORRENT_ROUTING"]["instances"]["qui:2"] = {"types": {"TV": {}}, "defaults": {"local_path": str(root / "other"), "remote_path": "/tv"}}
    unrelated = "/media" if args.shared else "/other"
    rows = [
        {"hash": f"{i:040x}", "name": f"Other{i}", "size": 123, "state": "stalledUP", "progress": 1, "save_path": unrelated, "content_path": f"{unrelated}/{i}"}
        for i in range(args.size)
    ]
    added = {}
    calls = Counter()
    checks = 0

    async def respond(req):
        nonlocal checks
        await asyncio.sleep(args.latency / 1000)
        path = req.url.path
        action = path.split("/")[-1]
        q = req.url.params
        if action == "openapi.json":
            calls["schema"] += 1
            return httpx.Response(200, content=schema)
        if action == "version":
            calls["version"] += 1
            return httpx.Response(200, json={"version": "v1"})
        if action == "instances":
            calls["discovery"] += 1
            return httpx.Response(200, json=[{"id": i, "name": str(i), "connected": True} for i in (1, 2)])
        if req.method == "POST":
            if action in ("add", "torrents"):
                h = next(h for h, b in payloads.items() if b in req.content)
                calls["add"] += 1
                if b'name="skip_checking"\r\n\r\nfalse\r\n' in req.content:
                    checks += 1
                added[h] = {
                    "hash": h,
                    "name": release.name,
                    "size": torrent.size,
                    "save_path": "/media",
                    "auto_tmm": False,
                    "content_path": "/media/" + release.name,
                    "state": "stoppedUP",
                    "progress": 1,
                }
                return httpx.Response(200, text="Ok.") if args.legacy else httpx.Response(201, json={"added": 1})
            calls["resume"] += 1
            return httpx.Response(200, json={})
        if action == "files":
            calls["files"] += 1
            return httpx.Response(200, json=[{"name": release.name, "size": torrent.size, "progress": 1}])
        if action == "export":
            calls["export"] += 1
            return httpx.Response(200, content=payloads[path.split("/")[-2]])
        filters = json.loads(q.get("filters", "{}"))
        hashes = filters.get("hashes", [])
        h = q.get("hashes") or q.get("search") or next(iter(hashes), None)
        if h:
            calls["exact" if not q.get("search") else "fuzzy"] += 1
            data = [added[h]] if h in added else []
        elif "expr" in filters:
            if '"/media/Orbit.mkv/" startsWith ContentPath' not in filters["expr"]:
                raise RuntimeError("Unexpected ownership query")
            calls["ownership"] += 1
            candidates = rows if "/2/" in path else [*rows, *added.values()]
            data = [row for row in candidates if "/media/Orbit.mkv/".startswith(row["content_path"])]
        else:
            calls["inventory"] += 1
            data = rows + ([] if "/2/" in path else list(added.values()))
        if args.legacy:
            return httpx.Response(200, json=data)
        limit = int(q.get("limit", 2000))
        offset = int(q["page"]) * limit
        return httpx.Response(200, json={"torrents": data[offset : offset + limit], "total": len(data), "hasMore": offset + limit < len(data)})

    http_client = httpx.AsyncClient

    def offline(**kwargs):
        return http_client(transport=httpx.MockTransport(respond), **kwargs)

    with patch("httpx.AsyncClient", offline), patch("src.clients.record_event_async", new=AsyncMock()):
        start = time.perf_counter()
        for tracker in trackers:
            await Clients(config).add_to_client(meta, tracker, cross=tracker == "FOUR")
        ms = round((time.perf_counter() - start) * 1000, 1)
    if len(added) != 4 or calls["resume"] != 3:
        raise RuntimeError(f"Workload incomplete {calls}")
    return ms, calls, checks


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy", action="store_true")
    parser.add_argument("--shared", action="store_true", help="Assign two clients with the same local and remote roots.")
    parser.add_argument("--two", action="store_true", help="Assign a second client on disjoint storage.")
    parser.add_argument("--schema", type=Path, required=True)
    parser.add_argument("--latency", type=float, default=2)
    parser.add_argument("--size", type=int, default=10000)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    timings = []
    for _ in range(args.runs):
        with tempfile.TemporaryDirectory() as tmp:
            ms, calls, checks = await measure(args, Path(tmp), args.schema.read_bytes())
            timings.append(ms)
    print(json.dumps({"size": args.size, "ms": timings, "median": statistics.median(timings), "requests": sum(calls.values()), "counts": calls, "client_checks": checks}))


if __name__ == "__main__":
    asyncio.run(main())
