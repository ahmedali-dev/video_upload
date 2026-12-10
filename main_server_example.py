"""Example MAIN SERVER (your application backend) in front of the upload server.

    end-user client ──► main server ──► upload server
                           │  (holds the master key; decides who may upload)
                           ◄── upload_id + upload_token
    end-user client ──────────────────► upload server   (the video bytes go
                                                         straight here, not
                                                         through the main server)
    end-user client ──► main server  "I'm done"  ──► upload server (verify)

The main server never carries the video data, and the end user never sees the
master key: they only get a token that works for that one upload.

Run (the upload server must already be running):

    export UPLOAD_SERVER_URL=http://127.0.0.1:8000         # how THIS server reaches it
    export UPLOAD_SERVER_PUBLIC_URL=http://192.168.1.50:8000   # how CLIENTS reach it
    export UPLOAD_SERVER_API_KEY=<same value as VIDEO_UPLOAD_API_KEY>
    uvicorn main_server_example:app --port 9000

Routes (replace `current_user` with your real authentication):

    POST /api/videos/uploads                  start an upload for the logged-in user
    POST /api/videos/uploads/{id}/confirm     verify with the upload server that it finished
"""
from __future__ import annotations

import os
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field


class NewUpload(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0, description="Total file size in bytes")
    sha256: Optional[str] = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$",
                               description="Hex SHA-256 of the whole file; may be sent to /complete instead")


def current_user() -> str:
    """PLACEHOLDER. Replace with your real auth (session cookie, JWT, ...)
    and return the logged-in user's id."""
    return "demo-user"


def create_backend_app(
    *,
    upload_server_url: str,
    public_upload_url: str,
    api_key: str | None,
    http_client: httpx.Client | None = None,
) -> FastAPI:
    upstream = http_client or httpx.Client(base_url=upload_server_url, timeout=30)
    master_headers = {"X-API-Key": api_key} if api_key else {}

    # Stand-in for YOUR database table: upload_id -> who started it, and its state.
    uploads: dict[str, dict] = {}

    def call_upload_server(method: str, path: str, json: dict | None = None) -> dict:
        try:
            response = upstream.request(method, path, headers=master_headers, json=json)
        except httpx.TransportError as exc:
            raise HTTPException(502, "Upload server is unreachable") from exc
        if response.status_code == 401:
            # Our own master key is wrong: a server misconfiguration, not the user's fault.
            raise HTTPException(502, "Main server is not authorised on the upload server")
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text
            raise HTTPException(response.status_code, detail)  # 413, 415, 507 ... reach the user
        return response.json()

    app = FastAPI(title="Main server (example)")

    @app.post("/api/videos/uploads", status_code=201)
    def start_upload(body: NewUpload, user: str = Depends(current_user)):
        # Put YOUR rules here: quotas, permissions, "does this property exist?", ...
        info = call_upload_server("POST", "/api/v1/uploads", json=body.model_dump(exclude_none=True))
        uploads[info["upload_id"]] = {
            "user": user,
            "filename": info["filename"],
            "size": info["size"],
            "status": "uploading",
        }
        return {
            "upload_id": info["upload_id"],
            "upload_token": info["upload_token"],  # sent as X-Upload-Token by the client
            "upload_url": f"{public_upload_url.rstrip('/')}/api/v1/uploads/{info['upload_id']}",
            "chunk_size": info["chunk_size"],
            "filename": info["filename"],
            "size": info["size"],
        }

    @app.post("/api/videos/uploads/{upload_id}/confirm")
    def confirm_upload(upload_id: str, user: str = Depends(current_user)):
        row = uploads.get(upload_id)
        if row is None or row["user"] != user:
            raise HTTPException(404, "Unknown upload")
        # Never trust the client's "I'm done": ask the upload server.
        info = call_upload_server("GET", f"/api/v1/uploads/{upload_id}")
        if info["status"] != "complete":
            raise HTTPException(409, {"message": "Upload is not finished", "offset": info["offset"], "size": info["size"]})
        row["status"] = "complete"
        row["stored_as"] = info["stored_as"]
        # Save `stored_as` against your own record (property, listing, ...) here.
        return {"upload_id": upload_id, "status": "complete", "stored_as": info["stored_as"]}

    return app


app = create_backend_app(
    upload_server_url=os.environ.get("UPLOAD_SERVER_URL", "http://127.0.0.1:8000"),
    public_upload_url=os.environ.get("UPLOAD_SERVER_PUBLIC_URL", "http://127.0.0.1:8000"),
    api_key=os.environ.get("UPLOAD_SERVER_API_KEY"),
)
