#!/usr/bin/env python3
"""Resumable uploader.

Normal use (client -> main server -> upload server):

    python client_example.py http://main-server:9000 movie.mp4 --backend \
        --header "Authorization: Bearer <your login token>"

  1. asks the MAIN server to start an upload (it returns upload_id + token)
  2. sends the video bytes straight to the upload server with that token
  3. tells the main server it is done; the main server verifies it

Direct use with the master key (testing, trusted scripts only):

    python client_example.py http://upload-server:8000 movie.mp4 --api-key SECRET

Several files at once (up to --parallel at a time, default 3):

    python client_example.py http://upload-server:8000 a.mp4 b.mp4 c.mp4 --api-key SECRET --parallel 4

Speed: each file's SHA-256 is computed in a background thread WHILE it uploads and is sent
with the final "complete" call, so hashing adds no waiting time before the first byte.
Parallel files keep the link busy while one file is between requests.

If the connection drops, run the same command again: each upload continues from
where the server stopped. State is kept in "<file>.upload" next to each video.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

TIMEOUT = httpx.Timeout(connect=10, read=600, write=600, pool=10)


def sha256_of(path: Path, block: int = 4 * 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while data := f.read(block):
            digest.update(data)
    return digest.hexdigest()


def read_chunks(path: Path, offset: int, length: int, block: int = 256 * 1024):
    """Yield up to `length` bytes of the file from `offset`, in small blocks."""
    with open(path, "rb") as f:
        f.seek(offset)
        left = length
        while left > 0:
            data = f.read(min(block, left))
            if not data:
                break
            left -= len(data)
            yield data


_print_lock = threading.Lock()


def say(message: str) -> None:
    with _print_lock:
        print(message, flush=True)


def send_file(client: httpx.Client, url: str, path: Path, offset: int, size: int,
              chunk_size: int, retries: int = 8, label: str | None = None) -> None:
    """Send the file's bytes to `url` (…/api/v1/uploads/<id>), resuming through failures.

    `client` already carries the credential header (X-Upload-Token or X-API-Key).
    """
    failures = 0
    label = label or path.name
    last_step = -1
    while offset < size:
        length = min(chunk_size, size - offset)
        try:
            r = client.patch(
                url,
                headers={"Upload-Offset": str(offset), "Content-Type": "application/offset+octet-stream"},
                content=read_chunks(path, offset, length),
            )
            if r.status_code == 409:
                # Offset mismatch, or another request still writing: ask the server.
                status = client.get(url).json()
                if status["status"] == "complete" or status["offset"] >= size:
                    return
                offset = status["offset"]
                time.sleep(0.5)
                continue
            r.raise_for_status()
            offset = r.json()["offset"]
            failures = 0
            step = int(offset * 10 / size)
            if step != last_step:                      # one line per 10%, safe with several files at once
                last_step = step
                say(f"{label}: {offset / size:4.0%}  ({offset}/{size} bytes)")
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500:
                raise
            failures += 1
            if failures > retries:
                raise
            wait = min(2 ** failures, 30)
            say(f"{label}: connection problem ({exc!r}); retrying in {wait}s")
            time.sleep(wait)
            r = client.get(url)  # how much did the server keep?
            if r.status_code == 200:
                offset = r.json()["offset"]


def upload_via_backend(backend_url: str, path: Path, backend_headers: dict[str, str],
                       chunk_size: int | None = None, retries: int = 8, hash_pool=None) -> dict:
    size = path.stat().st_size
    sidecar = path.with_suffix(path.suffix + ".upload")
    backend = httpx.Client(headers=backend_headers, timeout=TIMEOUT)
    # Hash in the background; the result is only needed for the final "complete" call.
    hashing = (hash_pool or ThreadPoolExecutor(1)).submit(sha256_of, path)

    session = json.loads(sidecar.read_text()) if sidecar.exists() else None
    offset = 0

    if session:  # try to resume
        probe = httpx.Client(headers={"X-Upload-Token": session["upload_token"]}, timeout=TIMEOUT)
        r = probe.get(session["upload_url"])
        if r.status_code == 200 and r.json()["size"] == size and r.json()["status"] == "uploading":
            offset = r.json()["offset"]
            say(f"{path.name}: resuming upload {session['upload_id']} at {offset}/{size} bytes")
        else:
            session = None  # expired, finished or a different file

    if not session:
        r = backend.post(f"{backend_url.rstrip('/')}/api/videos/uploads",
                         json={"filename": path.name, "size": size})
        r.raise_for_status()
        session = r.json()
        sidecar.write_text(json.dumps(session))

    chunk_size = chunk_size or session["chunk_size"]
    uploader = httpx.Client(headers={"X-Upload-Token": session["upload_token"]}, timeout=TIMEOUT)
    url = session["upload_url"]

    send_file(uploader, url, path, offset, size, chunk_size, retries)

    r = uploader.post(f"{url}/complete", json={"sha256": hashing.result()})  # verify size, hash and format
    r.raise_for_status()
    r = backend.post(f"{backend_url.rstrip('/')}/api/videos/uploads/{session['upload_id']}/confirm")
    r.raise_for_status()
    sidecar.unlink(missing_ok=True)
    return r.json()


def upload(base_url: str, path: Path, api_key: str | None, chunk_size: int | None = None,
           retries: int = 8, hash_pool=None) -> dict:
    """Direct upload to the upload server using the master key (no main server)."""
    headers = {"X-API-Key": api_key} if api_key else {}
    size = path.stat().st_size
    client = httpx.Client(headers=headers, timeout=TIMEOUT)
    hashing = (hash_pool or ThreadPoolExecutor(1)).submit(sha256_of, path)
    r = client.post(f"{base_url.rstrip('/')}/api/v1/uploads", json={"filename": path.name, "size": size})
    r.raise_for_status()
    info = r.json()
    url = f"{base_url.rstrip('/')}/api/v1/uploads/{info['upload_id']}"
    send_file(client, url, path, 0, size, chunk_size or info["chunk_size"], retries)
    r = client.post(f"{url}/complete", json={"sha256": hashing.result()})
    r.raise_for_status()
    return r.json()


def upload_many(paths: list[Path], one, parallel: int = 3) -> list[tuple[Path, dict | None, str | None]]:
    """Run `one(path, hash_pool)` for every file, `parallel` at a time. Returns (path, result, error)."""
    out: list[tuple[Path, dict | None, str | None]] = []
    with ThreadPoolExecutor(max(1, parallel)) as pool, ThreadPoolExecutor(2) as hash_pool:
        futures = [(p, pool.submit(one, p, hash_pool)) for p in paths]
        for p, f in futures:
            try:
                out.append((p, f.result(), None))
            except Exception as exc:  # one bad file must not stop the others
                out.append((p, None, repr(exc)))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("server", help="main server URL (with --backend) or upload server URL")
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--backend", action="store_true", help="`server` is your main server")
    parser.add_argument("--header", action="append", default=[], metavar="'Name: value'",
                        help="header for the main server, e.g. login token (repeatable)")
    parser.add_argument("--api-key", help="master key (direct mode only)")
    parser.add_argument("--chunk-mb", type=float, help="request size in MiB (default: server's suggestion)")
    parser.add_argument("--parallel", type=int, default=3, help="files uploaded at the same time (default 3)")
    args = parser.parse_args()

    chunk = int(args.chunk_mb * 1024 * 1024) if args.chunk_mb else None
    if args.backend:
        headers = {k.strip(): v.strip() for k, v in (h.split(":", 1) for h in args.header)}
        one = lambda p, hp: upload_via_backend(args.server, p, headers, chunk, hash_pool=hp)
    else:
        one = lambda p, hp: upload(args.server, p, args.api_key, chunk, hash_pool=hp)

    started = time.time()
    results = upload_many(args.files, one, args.parallel)
    failed = 0
    for path, result, error in results:
        if error:
            failed += 1
            print(f"FAILED {path.name}: {error}")
        else:
            print(f"Done {path.name}: {result}")
    total = sum(p.stat().st_size for p, r, e in results if not e)
    secs = max(time.time() - started, 1e-9)
    print(f"{len(results) - failed} of {len(results)} uploaded, {total / 1048576 / secs:.0f} MB/s overall")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
