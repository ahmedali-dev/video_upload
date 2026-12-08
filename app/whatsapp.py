"""Send a stored video to a WhatsApp number, through WAHA (a WhatsApp HTTP API in Docker) or Neonize.

Two backends sit behind the same login / send code:
  * WAHA     (VIDEO_UPLOAD_WAHA_URL=http://localhost:3000): WhatsApp runs in a Docker container and this
             server only makes HTTP calls. Works on any Python 3.9+, nothing native to install.
  * Neonize  (default without WAHA_URL): a Python library; needs Python 3.10+ and libmagic.

The server is logged in to WhatsApp as a *linked device* of one phone, exactly like WhatsApp Web.
The server logs in in the background after it starts serving (unless VIDEO_UPLOAD_WHATSAPP_REQUIRED
is set, in which case start-up waits for the login): if there is no saved session, the login waits
until a QR code is scanned (WhatsApp > Linked devices > Link a device). The code is shown on the
WhatsApp setup page (/v1/front-end/whatsapp), not in the terminal. The session is stored in a
small database file and reused, so the QR is needed only once.

    python -m app.whatsapp login            pair ahead of time (QR in the terminal)
    python -m app.whatsapp login --phone 9665XXXXXXXX      pair with a code instead of a QR
    python -m app.whatsapp logout           unlink this server from the phone

Notes
* Neonize needs Python 3.10+ and loads the *whole file* into memory, so sending is limited in size.
* This is an unofficial WhatsApp Web client. Use it only to message people who expect to hear from
  you; WhatsApp can restrict accounts that send unsolicited messages.
* A send is never retried automatically: if it fails half-way the video may still have arrived.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import logging
import mimetypes
import re
import sys
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from . import media
from .config import Settings, load_settings

log = logging.getLogger("video_upload.whatsapp")

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _python_version() -> tuple:
    return tuple(sys.version_info[:2])


class WhatsAppError(Exception):
    """An error the API can show to the caller. `status` is the HTTP status to use."""

    def __init__(self, status: int, message: str, *, ambiguous: bool = False):
        super().__init__(message)
        self.status = status
        self.message = message
        self.ambiguous = ambiguous


def normalize_phone(raw: str, default_country_code: Optional[str] = None) -> str:
    """Return the digits of an international number (no +), or raise ValueError.

    Accepts "+966 50 123 4567", "00966501234567", Arabic-Indic digits, and (when a default country
    code is configured) national numbers written with a leading 0.
    """
    text = (raw or "").translate(_ARABIC_DIGITS).strip()
    text = re.sub(r"[\s\-().]", "", text)
    if text.startswith("+"):
        text = text[1:]
    elif text.startswith("00"):
        text = text[2:]
    elif text.startswith("0") and default_country_code:
        text = default_country_code.lstrip("+") + text[1:]
    if not (text.isascii() and text.isdigit()) or not 8 <= len(text) <= 15 or text.startswith("0"):
        raise ValueError("Enter the number with its country code, for example +966501234567")
    return text


def mask(phone: str) -> str:
    return "…" + phone[-4:] if len(phone) > 4 else "…"


# --------------------------------------------------------------------------- the library behind a small interface


@dataclass
class Handlers:
    on_qr: Callable[[bytes], None]
    on_connected: Callable[[], None]
    on_paired: Callable[[str], None]
    on_logged_out: Callable[[str], None]
    on_disconnected: Callable[[], None]
    on_failure: Callable[[str], None]
    on_exit: Callable[[Optional[str]], None]   # the connection thread ended (error text, or None)


class NeonizeBackend:
    """The real thing. Everything that touches Neonize lives here so the rest can be tested."""

    name = "neonize"

    def __init__(self, session_path: Path):
        try:
            from neonize.client import NewClient
        except ImportError as exc:  # pragma: no cover - depends on the machine
            v = _python_version()
            if v < (3, 10):
                why = f"this is Python {v[0]}.{v[1]}; Neonize needs 3.10 or newer (make a venv with a newer Python)"
            else:
                why = f"Neonize could not be imported ({exc}); run `pip install -r requirements-whatsapp.txt` in THIS environment"
            raise WhatsAppError(503, f"WhatsApp is unavailable: {why}") from exc
        session_path.parent.mkdir(parents=True, exist_ok=True)
        self._client = NewClient(str(session_path))     # the name is also the session database file
        self._thread: Optional[threading.Thread] = None

    def start(self, h: Handlers) -> None:
        from neonize.events import ConnectedEv, ConnectFailureEv, DisconnectedEv, LoggedOutEv, PairStatusEv

        c = self._client
        # Plain functions (not bound methods): Neonize keeps weak references to bound methods.
        c.event.qr(lambda client, data: h.on_qr(data))

        @c.event(ConnectedEv)
        def _connected(client, ev):
            h.on_connected()

        @c.event(PairStatusEv)
        def _paired(client, ev):
            if ev.Error:
                h.on_failure(ev.Error)
            else:
                h.on_paired(ev.ID.User)

        @c.event(LoggedOutEv)
        def _logged_out(client, ev):
            h.on_logged_out(str(ev.Reason))

        @c.event(DisconnectedEv)
        def _disconnected(client, ev):
            h.on_disconnected()

        @c.event(ConnectFailureEv)
        def _failure(client, ev):
            h.on_failure(f"{ev.Reason} {ev.Message}".strip())

        def run():
            error = None
            try:
                c.connect()                              # blocks until stop() or a fatal error
            except BaseException as exc:                 # noqa: BLE001 - reported, never raised in a thread
                error = str(exc) or exc.__class__.__name__
            h.on_exit(error)

        self._thread = threading.Thread(target=run, name="whatsapp", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        try:
            self._client.stop()
        except Exception:
            log.debug("stopping the WhatsApp client failed", exc_info=True)

    @property
    def connected(self) -> bool:
        flag = self._client.is_connected
        return bool(flag() if callable(flag) else flag)

    def account(self) -> Optional[str]:
        try:
            return self._client.get_me().JID.User or None
        except Exception:
            return None

    def pair_phone(self, phone: str) -> str:
        return self._client.PairPhone(phone, True)

    def is_on_whatsapp(self, phone: str) -> bool:
        return any(r.IsIn for r in self._client.is_on_whatsapp(phone))

    def send(self, phone: str, path: Path, caption: Optional[str], kind: str, filename: str) -> str:
        from neonize.utils import build_jid

        jid = build_jid(phone)
        if kind == "video":
            response = self._client.send_video(jid, str(path), caption=caption)
        elif kind == "image" and hasattr(self._client, "send_image"):
            response = self._client.send_image(jid, str(path), caption=caption)
        else:
            # No image call on this client version: the picture still arrives, as a file.
            mimetype = mimetypes.guess_type(filename)[0] or "video/mp4"
            response = self._client.send_document(jid, str(path), caption=caption, filename=filename,
                                                  mimetype=mimetype)
        return str(response.ID)

    def send_text(self, chat_id: str, text: str) -> str:
        """Send a plain text message to a chat id (phone, group, or LID). Returns the message id.

        `chat_id` is a full JID string: "9665…@c.us" for a phone, "120363…@g.us" for a group
        (dashed ids included), or "123…@lid". `send_message` parses the "@" form into a JID.
        """
        from neonize.utils import build_jid

        user, _, server = chat_id.partition("@")
        if server in ("g.us", "lid"):
            jid = build_jid(user, server=server)
        else:                                   # no suffix, or @c.us: a phone number
            jid = build_jid(user or chat_id)
        return str(self._client.send_message(jid, text).ID)

    def list_groups(self) -> list:
        """The groups this account has joined, as [{"id", "name"}]."""
        from neonize.utils import Jid2String

        return [{"id": Jid2String(g.JID), "name": g.GroupName or ""}
                for g in self._client.get_joined_groups()]

    def logout(self) -> None:
        self._client.logout()


class WahaBackend:
    """WAHA over HTTP. The WhatsApp session lives in the WAHA container, not in this process.

    A background thread watches the session status and reports it through the same handlers the
    Neonize backend uses, so the terminal login, status and send rules are shared.
    Stopping this backend only stops watching: the session stays linked in WAHA.
    """

    name = "waha"

    def __init__(self, url: str, api_key: Optional[str] = None, session: str = "default", http=None,
                 poll_seconds: float = 1.0, idle_poll_seconds: float = 5.0, inline_max_bytes: int = 5 * 1024 * 1024):
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - depends on the machine
            raise WhatsAppError(503, "WhatsApp is unavailable: httpx is missing; run `pip install -r requirements-waha.txt`") from exc
        self._httpx = httpx
        self.url = url.rstrip("/")
        self.session = session
        headers = {"X-Api-Key": api_key} if api_key else {}
        self._http = http or httpx.Client(base_url=self.url, headers=headers, timeout=httpx.Timeout(15.0))
        self._poll, self._idle_poll = poll_seconds, idle_poll_seconds
        self.inline_max_bytes = inline_max_bytes   # files over this go by signed link (WAHA downloads them itself);
                                                   # 5 MB by default: base64 adds a third, and a link is faster
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._status: Optional[str] = None
        self._me: Optional[str] = None
        self.fatal = False                      # the watcher gave up (WAHA unreachable, key refused, session failed)

    # ---- watching the session --------------------------------------------------------------

    def _info(self) -> Optional[dict]:
        r = self._http.get(f"/api/sessions/{self.session}")
        if r.status_code == 404:
            return None
        if r.status_code in (401, 403):
            raise WhatsAppError(401, "WAHA refused the API key: set VIDEO_UPLOAD_WAHA_API_KEY to the same value as WAHA_API_KEY")
        r.raise_for_status()
        return r.json()

    def _start_session(self) -> None:
        r = self._http.post(f"/api/sessions/{self.session}/start")
        if r.status_code == 404:                                   # the session does not exist yet
            r = self._http.post("/api/sessions", json={"name": self.session, "start": True})
        if r.status_code in (401, 403):
            raise WhatsAppError(401, "WAHA refused the API key: set VIDEO_UPLOAD_WAHA_API_KEY to the same value as WAHA_API_KEY")
        if r.status_code >= 400 and r.status_code != 422:          # 422: "already started" on some versions
            r.raise_for_status()

    def _qr_value(self) -> Optional[str]:
        r = self._http.get(f"/api/{self.session}/auth/qr", params={"format": "raw"}, headers={"Accept": "application/json"})
        if r.status_code != 200:
            return None
        return r.json().get("value")

    def session_info(self) -> Optional[dict]:
        """The session as WAHA reports it right now, remembered on the backend (None when it does not exist)."""
        info = self._info()
        if info is not None:
            self._status = info.get("status")
            if self._status == "WORKING":
                self._me = ((info.get("me") or {}).get("id") or "").split("@")[0] or None
        return info

    def qr_value(self) -> Optional[str]:
        """The QR code value WAHA is showing right now, or None."""
        return self._qr_value()

    def qr_image(self) -> Optional[bytes]:
        """The QR code WAHA is showing right now, as PNG bytes, or None.

        WAHA's QR endpoint returns the image itself; the raw value is only
        used for the terminal. Anything that is not a PNG is not a QR code.
        """
        try:
            r = self._http.get(f"/api/{self.session}/auth/qr", headers={"Accept": "image/png"}, timeout=3.0)
        except self._httpx.TransportError:
            return None
        if r.status_code != 200:
            return None
        if "image" not in (r.headers.get("content-type") or "") and bytes(r.content)[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        return bytes(r.content)

    def start(self, h: Handlers) -> None:
        def run():
            error: Optional[str] = None
            seen_waha = working = ever_working = False
            last_qr = None
            try:
                while not self._stop.is_set():
                    try:
                        info = self._info()
                        seen_waha = True
                        status = (info or {}).get("status")
                        self._status = status
                        if info is None or status == "STOPPED":
                            if ever_working:
                                h.on_logged_out("the WAHA session was stopped")
                            self._start_session()
                        elif status == "WORKING":
                            self._me = ((info.get("me") or {}).get("id") or "").split("@")[0] or None
                            if not working:
                                working = ever_working = True
                                h.on_connected()
                        else:
                            if working:
                                working = False
                                h.on_logged_out(f"WAHA reports {status}") if status == "SCAN_QR_CODE" else h.on_disconnected()
                            if status == "SCAN_QR_CODE" and not ever_working:
                                value = self._qr_value()
                                if value and value != last_qr:
                                    last_qr = value
                                    h.on_qr(value.encode())
                            elif status not in ("STARTING", "SCAN_QR_CODE"):
                                error = (f"The WAHA session is {status}. Look at the WAHA container's log "
                                         f"or its dashboard ({self.url}/dashboard)")
                                break
                    except WhatsAppError as exc:
                        error = exc.message
                        break
                    except self._httpx.TransportError as exc:
                        self._status = "UNREACHABLE"
                        if not seen_waha:
                            error = (f"Cannot reach WAHA at {self.url} ({exc.__class__.__name__}). Is the Docker container "
                                     f"running? Set VIDEO_UPLOAD_WAHA_URL if it is somewhere else")
                            break
                        if working:
                            working = False
                            h.on_disconnected()
                    except self._httpx.HTTPError as exc:
                        log.warning("WAHA status check failed: %s", exc)
                    self._stop.wait(self._idle_poll if working else self._poll)
            except BaseException as exc:  # noqa: BLE001 - reported, never raised in a thread
                error = error or str(exc) or exc.__class__.__name__
            if error:
                self.fatal = True
                h.on_failure(error)
            h.on_exit(error)

        self._thread = threading.Thread(target=run, name="whatsapp-waha", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=3)

    # ---- the interface the service uses ------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._status == "WORKING"

    def account(self) -> Optional[str]:
        return self._me

    def pair_phone(self, phone: str) -> str:
        r = self._http.post(f"/api/{self.session}/auth/request-code", json={"phoneNumber": phone})
        r.raise_for_status()
        return r.json()["code"]

    def is_on_whatsapp(self, phone: str) -> bool:
        r = self._http.get("/api/contacts/check-exists", params={"phone": phone, "session": self.session})
        r.raise_for_status()
        return bool(r.json().get("numberExists"))

    def send(self, phone: str, path: Path, caption: Optional[str], kind: str, filename: str,
             link: Optional[str] = None, progress: Optional[Callable[[str, int, int], None]] = None) -> str:
        report = progress or (lambda stage, done, total: None)
        mimetype = mimetypes.guess_type(filename)[0] or "video/mp4"
        size = path.stat().st_size
        what = "video" if kind == "video" else ("image" if kind == "image" else "file")
        # A video or document goes by signed link whenever one is supplied (a
        # public URL is set): WAHA downloads it from this server instead of
        # receiving the file as base64, which is a third bigger and slower to
        # push. Images are small and have no link, so they keep the size rule;
        # without a link at all, files over the limit are refused, as before.
        use_link = size > self.inline_max_bytes or (link is not None and kind != "image")
        if use_link and not link:
            raise WhatsAppError(413, f"This {what} is {size / 1048576:.0f} MB, too big to send to WAHA directly "
                                     f"(limit about {self.inline_max_bytes / 1048576:.0f} MB). Set VIDEO_UPLOAD_PUBLIC_URL to this "
                                     "server's address as WAHA sees it (for Docker on a Mac: http://host.docker.internal:8000) so "
                                     "WAHA can download it, or use Download instead. Nothing was sent.")
        file = {"mimetype": mimetype, "filename": filename}
        file.update({"url": link} if use_link else {"data": _MARKER})
        body = {"session": self.session, "chatId": f"{phone}@c.us", "caption": caption, "file": file}
        if kind == "video":
            body.update({"convert": False, "asNote": False})
        endpoint = "/api/sendImage" if kind == "image" else ("/api/sendVideo" if kind == "video" else "/api/sendFile")
        if use_link:
            content = json.dumps(body).encode()
            report("fetching", 0, 0)                  # WAHA downloads the file from this server: no byte count on our side
        else:
            content = _json_with_file(body, path, on_bytes=lambda n: report("uploading", n, size))
            report("uploading", 0, size)
        r = self._http.post(endpoint, content=content, headers={"Content-Type": "application/json"},
                            timeout=self._httpx.Timeout(15.0, read=900.0, write=900.0))
        if r.status_code in (401, 403):
            raise WhatsAppError(502, "WAHA refused the API key. Nothing was sent.")
        if 400 <= r.status_code < 500:
            detail = _waha_detail(r)
            log.warning("WAHA refused %s: %s %s", endpoint, r.status_code, detail)
            if _waha_file_not_found(r):
                # WAHA says it could not find the file — but a 404 has been seen
                # on a send that did arrive, so this does NOT prove nothing was
                # sent. Treat it like a 5xx: unconfirmed, never auto-retried.
                raise WhatsAppError(502, f"WAHA refused to send ({r.status_code}): {detail}. The {what} may or may not have arrived; "
                                         "check WhatsApp before sending again (it is not retried automatically).", ambiguous=True)
            raise WhatsAppError(502, f"WAHA refused to send ({r.status_code}): {detail}. Nothing was sent.")
        if r.status_code >= 400:                  # a 5xx: the video may or may not have been sent
            detail = _waha_detail(r)
            log.warning("WAHA failed %s: %s %s", endpoint, r.status_code, detail)
            raise WhatsAppError(502, f"WAHA failed ({r.status_code}): {detail}. The {what} may or may not have arrived; "
                                     "check WhatsApp before sending again (it is not retried automatically).", ambiguous=True)
        report("done", size, size)
        data = r.json()
        mid = data.get("id") if isinstance(data, dict) else None
        if isinstance(mid, dict):
            mid = mid.get("_serialized") or mid.get("id")
        return str(mid or "")

    def send_text(self, chat_id: str, text: str) -> str:
        """Send a plain text message to a chat id (phone@c.us, group@g.us, or user@lid).

        Returns the created message's id. sendText returns the created message itself:
        {"key": {"id": "…"}, "id": "…", …} — the id lives under key.id on most versions.
        """
        r = self._http.post("/api/sendText", json={"session": self.session, "chatId": chat_id, "text": text})
        if r.status_code in (401, 403):
            raise WhatsAppError(502, "WAHA refused the API key. Nothing was sent.")
        if 400 <= r.status_code < 500:
            detail = _waha_detail(r)
            log.warning("WAHA refused sendText: %s %s", r.status_code, detail)
            raise WhatsAppError(502, f"WAHA refused to send the text ({r.status_code}): {detail}. Nothing was sent.")
        if r.status_code >= 400:                  # a 5xx: the text may or may not have been sent
            detail = _waha_detail(r)
            log.warning("WAHA failed sendText: %s %s", r.status_code, detail)
            raise WhatsAppError(502, f"WAHA failed ({r.status_code}): {detail}. The text may or may not have arrived; "
                                     "check WhatsApp before sending again (it is not retried automatically).", ambiguous=True)
        data = r.json()
        mid = None
        if isinstance(data, dict):
            key = data.get("key")
            if isinstance(key, dict):
                mid = key.get("id")
            if mid is None:
                mid = data.get("id")
                if isinstance(mid, dict):
                    mid = mid.get("_serialized") or mid.get("id")
        return str(mid or "")

    def list_groups(self) -> list:
        """The groups this account is in, as [{"id", "name"}].

        GET /api/{session}/groups returns a bare array; some versions wrap it as {"groups": [...]}.
        The name field is "name" in the official examples but "subject" in some engine responses.
        """
        r = self._http.get(f"/api/{self.session}/groups")
        if r.status_code in (401, 403):
            raise WhatsAppError(502, "WAHA refused the API key.")
        if r.status_code >= 400:
            raise WhatsAppError(502, f"WAHA could not list groups ({r.status_code}): {_waha_detail(r)}")
        data = r.json()
        items = data.get("groups") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return []
        groups = []
        for g in items:
            if not isinstance(g, dict) or not g.get("id"):
                continue
            groups.append({"id": str(g["id"]), "name": str(g.get("name") or g.get("subject") or "")})
        return groups

    def logout(self) -> None:
        r = self._http.post(f"/api/sessions/{self.session}/logout")
        r.raise_for_status()


_MARKER = "\u0000FILE-DATA\u0000"


def _waha_detail(r) -> str:
    try:
        data = r.json()
        text = data.get("message") or data.get("error") or json.dumps(data)
    except Exception:
        text = r.text
    return str(text)[:300]


def _waha_file_not_found(r) -> bool:
    """True when WAHA's error body says the file was not found (key FILE_NOT_FOUND)."""
    try:
        data = r.json()
    except Exception:
        return False
    return isinstance(data, dict) and data.get("key") == "FILE_NOT_FOUND"


def _json_with_file(body: dict, path: Path, block: int = 3 * 1024 * 1024, on_bytes: Optional[Callable[[int], None]] = None):
    """Yield the JSON request body with the file inlined as base64, a few MB at a time.

    Avoids holding the file, its base64 text and the JSON string in memory together.
    """
    head, tail = json.dumps(body).split(json.dumps(_MARKER))
    yield (head + '"').encode()
    sent = 0
    with open(path, "rb") as f:
        while True:
            piece = f.read(block)                 # a multiple of 3 bytes, so base64 pieces join without padding
            if not piece:
                break
            yield base64.b64encode(piece)
            sent += len(piece)
            if on_bytes:
                on_bytes(sent)
    yield ('"' + tail).encode()


# --------------------------------------------------------------------------- the service


def print_qr(data: bytes, out=print) -> None:
    out("\n  Scan this QR code with WhatsApp on your phone:")
    out("  Settings > Linked devices > Link a device\n")
    import segno  # installed together with Neonize

    segno.make_qr(data).terminal(compact=True)


class WhatsAppService:
    """Owns the WhatsApp connection: login at start-up, status, and sending."""

    def __init__(self, settings: Settings, backend_factory: Optional[Callable[[], object]] = None, out=print):
        self.settings = settings
        self._factory = backend_factory or self._default_backend
        self._out = out
        self._backend = None
        # Parallel sends: at most `whatsapp_workers` at once, and never two to
        # the same number (order per recipient is preserved). The global lock
        # this replaces serialized everything, including WAHA, which is an HTTP
        # API and handles concurrent sends to different chats. Neonize stays
        # at 1 worker by default (see config), because its client is not
        # thread-safe and loads the whole file in memory.
        self._send_slots = threading.Semaphore(max(1, settings.whatsapp_workers))
        self._locks_guard = threading.Lock()
        self._phone_locks: dict[str, threading.Lock] = {}
        self._convert_locks: dict[str, threading.Lock] = {}
        self._connected = threading.Event()
        self._ended = threading.Event()
        self._last_qr: Optional[bytes] = None   # last QR the login handler saw (Neonize only hands out the text)
        self._login_running = False            # a login() call is in progress; the monitor stays out of its way
        self._monitor_stop = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None
        self.state = "stopped"      # stopped | connecting | waiting_for_scan | connected | disconnected | logged_out | error
        self.error: Optional[str] = None
        self._account: Optional[str] = None
        # Positive "is on WhatsApp" results, cached for 24 hours: a number
        # that exists does not stop existing between sends, and the check is
        # one HTTP round-trip per send. Negatives are never cached (a number
        # can be registered later), and a retry can bypass the cache.
        self._number_cache: dict[str, float] = {}
        self._number_cache_lock = threading.Lock()

    def _default_backend(self):
        s = self.settings
        if s.whatsapp_backend == "waha":
            # Link mode is the default when WAHA can download the file: a video
            # goes by signed link whenever one is supplied, whatever its size.
            # Without a public URL there is no link to give, so inline stays
            # available up to 35 MB (and above that the send is refused, as before).
            inline = 5 * 1024 * 1024 if s.public_url else 35 * 1024 * 1024
            return WahaBackend(s.waha_url, s.waha_api_key, s.waha_session, inline_max_bytes=inline)
        return NeonizeBackend(s.whatsapp_session_path)

    # ---- login ---------------------------------------------------------------------------------

    def login(self, wait_seconds: Optional[float] = None, pair_phone: Optional[str] = None,
              terminal_qr: bool = True) -> bool:
        """Connect, showing a QR code (or a pairing code) in the terminal if a login is needed.

        Blocks until connected, or until `wait_seconds` pass. Returns whether it is connected.

        With `terminal_qr=False` (the server) the QR code is not printed: scan it on the WhatsApp
        setup page instead. The code is stored for the page either way.
        """
        wait = self.settings.whatsapp_login_timeout_seconds if wait_seconds is None else wait_seconds
        pair_phone = pair_phone or self.settings.whatsapp_pair_phone
        deadline = time.monotonic() + wait
        self.error = None
        self._login_running = True
        self._out("WhatsApp: connecting…")
        while True:
            outcome = self._attempt(deadline, pair_phone, terminal_qr)
            if outcome == "connected":
                self._login_running = False
                return True
            if outcome == "expired" and time.monotonic() < deadline:
                self._out("WhatsApp: the QR code expired, showing a new one…" if terminal_qr else
                          "WhatsApp: the QR code expired, waiting for a new one…")
                self._backend.stop()                         # release the old connection before making a new one
                continue
            break
        if self._backend is not None:
            self._backend.stop()
        self.state = "error"
        if outcome in ("timeout", "expired"):
            self.error = "Timed out waiting for the WhatsApp login (the QR code was not scanned)"
        self.error = self.error or "Could not connect to WhatsApp"
        self._out(f"WhatsApp: not connected: {self.error}")
        self._login_running = False
        return False

    def start_monitor(self) -> None:
        """Start the background session monitor (idempotent).

        A login attempt watches the session only while it runs; once it
        ends — timeout, error, or a scan done another way (the terminal,
        the WAHA dashboard, a container restart) — the app would otherwise
        never learn the session connected, and the setup page would keep
        showing a dead QR code. The monitor polls the session every few
        seconds and keeps the state, the account and the last QR code
        current. It never touches the login flow's events and never
        prints a QR. Only WAHA sessions are monitored (other backends
        have no session to poll); the server starts it at start-up.
        """
        if self._monitor_thread is not None and self._monitor_thread.is_alive():
            return
        self._monitor_stop.clear()
        self._monitor_thread = threading.Thread(target=self._monitor_loop, name="whatsapp-monitor", daemon=True)
        self._monitor_thread.start()

    def _monitor_loop(self) -> None:
        while not self._monitor_stop.is_set():
            if self._login_running:
                self._monitor_stop.wait(0.5)
                continue
            backend = self._backend
            info_getter = getattr(backend, "session_info", None) if backend is not None else None
            if info_getter is None:
                self._monitor_stop.wait(2.0)
                continue
            try:
                info = info_getter()
            except WhatsAppError as exc:
                self.error = exc.message
                self.state = "error"
                self._last_qr = None
                self._monitor_stop.wait(2.0)
                continue
            except Exception:
                if self.state == "connected":
                    self.state = "disconnected"
                self._monitor_stop.wait(2.0)
                continue
            if info is None:
                self._last_qr = None
                if self.state in ("connected", "error"):
                    self.state = "disconnected"
                    self.error = None
            else:
                status = info.get("status")
                if status == "WORKING":
                    self._account = backend.account()
                    self.state = "connected"
                    self.error = None
                    self._last_qr = None
                elif status == "SCAN_QR_CODE":
                    if self.state != "connected":
                        self.state = "waiting_for_scan"
                    self.error = None                     # still waiting: any earlier timeout is stale
                    value_getter = getattr(backend, "qr_value", None)
                    if value_getter is not None:
                        try:
                            value = value_getter()
                        except Exception:
                            value = None
                        if value and value.encode() != self._last_qr:
                            self._last_qr = value.encode()
                elif status == "STOPPED":
                    self._last_qr = None
                    if self.state == "connected":
                        self.state = "disconnected"
                elif status not in ("STARTING", "SCAN_QR_CODE"):
                    self.error = (f"The WAHA session is {status}. Look at the WAHA container's log "
                                  f"or its dashboard ({getattr(backend, 'url', '')}/dashboard)")
                    self.state = "error"
                    self._last_qr = None
            self._monitor_stop.wait(15.0 if self.state == "connected" else 2.0)

    def _attempt(self, deadline: float, pair_phone: Optional[str], terminal_qr: bool = True) -> str:
        """One connection attempt: "connected", "expired" (QR not scanned in time), "ended" or "timeout"."""
        self._connected.clear()
        self._ended.clear()
        self.state = "connecting"
        self._last_qr = None                     # a fresh attempt means a fresh code
        try:
            self._backend = self._factory()
        except WhatsAppError as exc:
            self.error = exc.message
            return "ended"
        self._backend.start(self._handlers(pair_phone, terminal_qr))
        while time.monotonic() < deadline:
            if self._connected.wait(0.2):
                self._account = self._backend.account()
                self.state = "connected"
                self._out(f"WhatsApp: connected{f' as +{self._account}' if self._account else ''}")
                return "connected"
            if self._ended.is_set():
                if self.state == "waiting_for_scan" and not getattr(self._backend, "fatal", False):
                    return "expired"
                return "ended"
        return "timeout"

    def _handlers(self, pair_phone: Optional[str], terminal_qr: bool = True) -> Handlers:
        requested = {"done": False}
        noted = {"done": False}      # the setup-page pointer, printed once per attempt

        def on_qr(data: bytes) -> None:
            self.state = "waiting_for_scan"
            self._last_qr = data
            if pair_phone:
                if not requested["done"]:
                    requested["done"] = True
                    threading.Thread(target=self._request_code, args=(pair_phone,), daemon=True).start()
                return
            if not terminal_qr:
                if not noted["done"]:
                    noted["done"] = True
                    self._out("WhatsApp: scan the QR code on the WhatsApp setup page (/v1/front-end/whatsapp)")
                return
            try:
                print_qr(data, self._out)
            except Exception:                                # a terminal that cannot draw it
                self._out(f"WhatsApp QR data (paste it into any QR generator): {data.decode(errors='replace')}")

        def on_paired(user: str) -> None:
            self._out(f"WhatsApp: paired with +{user}")

        def on_connected() -> None:
            self._connected.set()

        def on_logged_out(reason: str) -> None:
            self.state, self.error = "logged_out", f"logged out from the phone ({reason})"
            self._out("WhatsApp: this device was unlinked from the phone. Run `python -m app.whatsapp login` again.")

        def on_disconnected() -> None:
            if self.state == "connected":
                self.state = "disconnected"                  # Neonize reconnects by itself

        def on_failure(message: str) -> None:
            self.error = message
            self._last_qr = None                 # a failed session's code is dead; stop showing it

        def on_exit(error: Optional[str]) -> None:
            if error:
                self.error = error
            self._ended.set()

        return Handlers(on_qr, on_connected, on_paired, on_logged_out, on_disconnected, on_failure, on_exit)

    def _request_code(self, phone: str) -> None:
        try:
            code = self._backend.pair_phone(normalize_phone(phone, self.settings.whatsapp_country_code))
            self._out(f"\n  WhatsApp pairing code:  {code}")
            self._out("  On your phone: Settings > Linked devices > Link a device > Link with phone number instead\n")
        except Exception as exc:
            self.error = f"could not get a pairing code: {exc}"
            self._out(f"WhatsApp: {self.error}")

    def stop(self) -> None:
        self._monitor_stop.set()
        if self._monitor_thread is not None and self._monitor_thread is not threading.current_thread():
            self._monitor_thread.join(timeout=3)
        if self._backend is not None:
            self._backend.stop()
        self.state = "stopped"

    def qr_image(self) -> Optional[bytes]:
        """PNG bytes of the QR code to scan right now, or None when there is none.

        The last code the login watcher saw is drawn first: it is the
        freshest value (the watcher updates it every time WAHA rotates the
        code, about once a second) and drawing it here is instant, while
        asking WAHA for its PNG can wait up to 10 s for the session to
        reach SCAN_QR_CODE. WAHA's own PNG is the fallback for when no
        code has been seen yet (or segno is not installed).
        """
        if self._last_qr is not None:
            try:
                return self._draw_qr(self._last_qr)
            except ImportError:
                pass
        backend = self._backend
        if backend is not None:
            qr = getattr(backend, "qr_image", None)
            if qr is not None:
                image = qr()
                if image:
                    return image
        if self._last_qr is not None:
            raise WhatsAppError(503, "segno is not installed: run `pip install segno` to draw QR codes")
        return None

    @staticmethod
    def _draw_qr(data: bytes) -> bytes:
        import segno
        buf = io.BytesIO()
        segno.make_qr(data).save(buf, kind="png", scale=8, border=2)
        return buf.getvalue()

    def logout(self) -> None:
        if self._backend is None:
            raise WhatsAppError(503, "Not connected")
        self._backend.logout()
        self.state = "logged_out"

    # ---- status / send ---------------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        if self.state in ("connected", "disconnected") and self._backend is not None:
            try:
                return bool(self._backend.connected)
            except Exception:
                return False
        return False

    def _lock_for(self, table: dict, key: str) -> threading.Lock:
        with self._locks_guard:
            return table.setdefault(key, threading.Lock())

    def _is_on_whatsapp_cached(self, phone: str, *, bypass: bool = False) -> bool:
        """The backend's number check, with positive results cached for 24 hours."""
        if not bypass:
            with self._number_cache_lock:
                seen = self._number_cache.get(phone)
                if seen is not None and time.monotonic() - seen < 24 * 3600:
                    return True
        present = self._backend.is_on_whatsapp(phone)
        if present:
            with self._number_cache_lock:
                self._number_cache[phone] = time.monotonic()
        return present

    def invalidate_number(self, phone: str) -> None:
        """Forget a cached number check, so the next send (e.g. a retry) asks WhatsApp again."""
        with self._number_cache_lock:
            self._number_cache.pop(phone, None)

    def prewarm(self, path: Path) -> Optional[tuple]:
        """Build a video's WhatsApp-ready copy ahead of a send (blocking, best-effort).

        Runs prepare_for_whatsapp and, when the result is over the video cap,
        resize_for_whatsapp, writing to the same path a send would use — under
        the same per-source convert lock, so a send that arrives mid-conversion
        waits for this one instead of starting a second ffmpeg. Never raises:
        failures are logged and return None (the send converts it then).
        """
        if not self.settings.whatsapp_convert:
            return None
        try:
            path.stat()
        except OSError:
            return None
        copy = media.whatsapp_copy_path(self.settings.whatsapp_convert_dir, path.name)
        try:
            with self._lock_for(self._convert_locks, str(path)):
                send_path, how = media.prepare_for_whatsapp(
                    path, copy, ffmpeg=self.settings.ffmpeg_path, ffprobe=self.settings.ffprobe_path,
                    timeout=self.settings.whatsapp_convert_timeout_seconds,
                    encoder=self.settings.ffmpeg_encoder,
                    target_height=self.settings.whatsapp_target_height, crf=self.settings.whatsapp_crf,
                    target_bytes=self.settings.whatsapp_video_max_bytes,
                    compress_height=self.settings.whatsapp_compress_height,
                    compress_crf=self.settings.whatsapp_compress_crf,
                    compress_min_bytes=self.settings.whatsapp_compress_min_bytes)
                try:
                    current = send_path.stat().st_size
                except OSError:
                    current = 0
                if current > self.settings.whatsapp_video_max_bytes:
                    send_path, how = media.resize_for_whatsapp(
                        send_path, copy, self.settings.whatsapp_video_max_bytes,
                        ffmpeg=self.settings.ffmpeg_path, ffprobe=self.settings.ffprobe_path,
                        timeout=self.settings.whatsapp_convert_timeout_seconds,
                        encoder=self.settings.ffmpeg_encoder,
                        target_height=self.settings.whatsapp_target_height)
            return send_path, how
        except media.ConvertError as exc:
            log.info("Pre-warm for %s failed (%s); the send will convert it then", path.name, exc)
            return None
        except Exception:
            log.warning("Pre-warm for %s failed", path.name, exc_info=True)
            return None

    def status(self) -> dict:
        return {"enabled": True, "backend": self.settings.whatsapp_backend, "state": self.state, "connected": self.connected,
                "account": mask(self._account) if self._account else None, "error": self.error,
                "video_max_bytes": self.settings.whatsapp_video_max_bytes, "max_bytes": self.settings.whatsapp_max_bytes,
                "convert": bool(self.settings.whatsapp_convert), "queue_delay_seconds": self.settings.whatsapp_queue_delay_seconds,
                "workers": max(1, self.settings.whatsapp_workers),
                "parallel_same_number": bool(self.settings.whatsapp_parallel_same_number),
                "batch_max": self.settings.whatsapp_batch_max, "public_url": bool(self.settings.public_url)}

    def send_video(self, to: str, path: Path, caption: Optional[str] = None, filename: Optional[str] = None,
                   as_document: Optional[bool] = None, link: Optional[str] = None,
                   progress: Optional[Callable[[str, int, int], None]] = None,
                   bypass_number_cache: bool = False) -> dict:
        """Send the file at `path` (blocking). Raises WhatsAppError; never retries.

        `progress(stage, done, total)` is called from this thread as the send moves on: stage is one of checking,
        converting, uploading (done/total are bytes), fetching, sending, done. Errors inside it are ignored.
        `bypass_number_cache` re-checks the number with WhatsApp instead of trusting the 24-hour cache
        (used for a retry, when the number may have changed)."""
        def report(stage: str, done: int = 0, total: int = 0) -> None:
            if progress:
                try:
                    progress(stage, done, total)
                except Exception:
                    log.debug("progress callback failed", exc_info=True)
        try:
            phone = normalize_phone(to, self.settings.whatsapp_country_code)
        except ValueError as exc:
            raise WhatsAppError(400, str(exc)) from exc
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise WhatsAppError(404, "The video file is missing") from exc
        limit = self.settings.whatsapp_max_bytes
        if size > limit:
            raise WhatsAppError(413, f"This video is {size / 1048576:.0f} MB; sending through WhatsApp is limited to "
                                     f"{limit / 1048576:.0f} MB. Use Download instead.")
        video_max = self.settings.whatsapp_video_max_bytes
        # Auto (None) sends a playable video: a video over the video cap is resized with ffmpeg to fit it,
        # and only falls back to a document when resizing fails. An explicit as_document=True is honoured.
        kind = "document" if as_document else "video"
        send_path, send_name, note, converted = path, filename or path.name, None, None
        timings: dict[str, float] = {}      # seconds per stage, so a slow send shows where the time went
        # One send per number at a time (order preserved), up to `workers`
        # sends to different numbers at once. WAHA's httpx client is used
        # concurrently here; its connection pool handles that. With
        # `whatsapp_parallel_same_number`, the per-number lock is skipped and
        # several videos to one number go out together (in any order).
        phone_lock = nullcontext() if self.settings.whatsapp_parallel_same_number else self._lock_for(self._phone_locks, phone)
        with phone_lock, self._send_slots:
            if not self.connected:
                raise WhatsAppError(503, "WhatsApp is not connected. Scan the QR code on the WhatsApp setup page (/v1/front-end/whatsapp), "
                                         "or run `python -m app.whatsapp login`.")
            report("checking")
            t0 = time.monotonic()
            try:
                present = self._is_on_whatsapp_cached(phone, bypass=bypass_number_cache)
            except Exception as exc:
                log.warning("WhatsApp number check failed", exc_info=True)
                raise WhatsAppError(502, "Could not check the number with WhatsApp; nothing was sent.") from exc
            if not present:
                raise WhatsAppError(422, "That number is not on WhatsApp. Nothing was sent.")
            timings["check"] = round(time.monotonic() - t0, 2)
            t0 = time.monotonic()
            if kind == "video" and self.settings.whatsapp_convert:
                # WhatsApp only plays MP4 (H.264 + AAC) as a video: a .mov or HEVC file is accepted and then never shows up.
                # Two workers converting the same video would write the same
                # `.part` file, so conversion of one source is serialized;
                # the cached copy makes the second one instant.
                report("converting")
                with self._lock_for(self._convert_locks, str(path)):
                    try:
                        send_path, converted = media.prepare_for_whatsapp(
                            path, media.whatsapp_copy_path(self.settings.whatsapp_convert_dir, path.name),
                            ffmpeg=self.settings.ffmpeg_path, ffprobe=self.settings.ffprobe_path,
                            timeout=self.settings.whatsapp_convert_timeout_seconds,
                            encoder=self.settings.ffmpeg_encoder,
                            target_height=self.settings.whatsapp_target_height, crf=self.settings.whatsapp_crf,
                            target_bytes=video_max,
                            compress_height=self.settings.whatsapp_compress_height,
                            compress_crf=self.settings.whatsapp_compress_crf,
                            compress_min_bytes=self.settings.whatsapp_compress_min_bytes)
                    except media.ConvertError as exc:
                        log.warning("Could not convert %s for WhatsApp: %s", path.name, exc)
                        kind, send_path, converted = "document", path, None
                        note = "This video could not be converted to a format WhatsApp plays, so it was sent as a document."
                    else:
                        if send_path != path:
                            send_name = Path(send_name).stem + ".mp4"
                            link = (link + ("&" if "?" in link else "?") + "variant=whatsapp") if link else link
            if kind == "video":
                # Over the video cap? Shrink it with ffmpeg instead of sending a document: the bitrate is
                # aimed at the cap from the duration, so a short clip keeps its quality. The resized copy
                # lives at the usual WhatsApp-copy path, so WAHA downloads it through the variant link.
                # Resizing is serialized per source, like conversion, and the cached copy makes repeats instant.
                try:
                    current = send_path.stat().st_size
                except OSError:
                    current = 0
                if current > video_max:
                    report("converting")
                    with self._lock_for(self._convert_locks, str(path)):
                        try:
                            send_path, converted = media.resize_for_whatsapp(
                                send_path, media.whatsapp_copy_path(self.settings.whatsapp_convert_dir, path.name),
                                video_max, ffmpeg=self.settings.ffmpeg_path, ffprobe=self.settings.ffprobe_path,
                                timeout=self.settings.whatsapp_convert_timeout_seconds,
                                encoder=self.settings.ffmpeg_encoder,
                                target_height=self.settings.whatsapp_target_height)
                        except media.ConvertError as exc:
                            log.warning("Could not resize %s for WhatsApp: %s", path.name, exc)
                            kind, send_path, converted = "document", path, None
                            note = (f"This video is {size / 1048576:.0f} MB, over WhatsApp's "
                                    f"{video_max / 1048576:.0f} MB video limit, and it could not be resized to fit, "
                                    "so it was sent as a document.")
                        else:
                            try:
                                resized_size = send_path.stat().st_size
                            except OSError:
                                resized_size = video_max + 1
                            if resized_size > video_max:
                                kind, send_path, converted = "document", path, None
                                note = (f"This video is {size / 1048576:.0f} MB, over WhatsApp's "
                                        f"{video_max / 1048576:.0f} MB video limit, and even resized it did not fit, "
                                        "so it was sent as a document.")
                            else:
                                send_name = Path(send_name).stem + ".mp4"
                                if link and "variant=" not in link:
                                    link = link + ("&" if "?" in link else "?") + "variant=whatsapp"
                                if converted == "resized":
                                    note = (f"Resized from {size / 1048576:.0f} MB to fit WhatsApp's "
                                            f"{video_max / 1048576:.0f} MB video limit.")
            if kind == "video":
                timings["convert"] = round(time.monotonic() - t0, 2)
            try:
                is_waha = getattr(self._backend, "name", "") == "waha"
                extra = {"link": link, "progress": progress and report} if is_waha else {}
                if not is_waha:
                    report("sending")
                t0 = time.monotonic()
                message_id = self._backend.send(phone, send_path, (caption or None), kind, send_name, **extra)
                timings["send"] = round(time.monotonic() - t0, 2)
            except WhatsAppError:
                raise                                        # refused before anything was sent
            except Exception as exc:
                log.warning("WhatsApp send to %s failed", mask(phone), exc_info=True)
                raise WhatsAppError(502, "Sending failed part-way. The video may or may not have arrived; check WhatsApp "
                                         "before sending it again (it is not retried automatically).", ambiguous=True) from exc
        log.info("Sent %s (%d bytes) to %s as %s%s in %.1fs (check %.1fs, convert %.1fs, send %.1fs)",
                 path.name, size, mask(phone), kind, f" ({converted})" if converted else "",
                 sum(timings.values()), timings.get("check", 0), timings.get("convert", 0), timings.get("send", 0))
        return {"message_id": message_id, "to": phone, "sent_as": kind, "size": size, "converted": converted,
                "note": note, "timings": timings}


    def send_image(self, to: str, path: Path, caption: Optional[str] = None, filename: Optional[str] = None,
                   progress: Optional[Callable[[str, int, int], None]] = None,
                   bypass_number_cache: bool = False) -> dict:
        """Send an image (a frame cut from a video) as a WhatsApp photo. Raises WhatsAppError; never retries.

        Mirrors `send_video` without the video conversion/resizing: images are already
        JPG/PNG/WEBP and small, so they go inline as base64 through the same per-number lock,
        connection and number checks, and the same queue rules. `progress(stage, done, total)`
        stages are checking / uploading (done/total are bytes) / fetching / sending / done.
        `bypass_number_cache` re-checks the number with WhatsApp instead of trusting the 24-hour cache.
        """
        def report(stage: str, done: int = 0, total: int = 0) -> None:
            if progress:
                try:
                    progress(stage, done, total)
                except Exception:
                    log.debug("progress callback failed", exc_info=True)
        try:
            phone = normalize_phone(to, self.settings.whatsapp_country_code)
        except ValueError as exc:
            raise WhatsAppError(400, str(exc)) from exc
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise WhatsAppError(404, "The image file is missing") from exc
        limit = self.settings.whatsapp_max_bytes
        if size > limit:
            raise WhatsAppError(413, f"This image is {size / 1048576:.0f} MB; sending through WhatsApp is limited to "
                                     f"{limit / 1048576:.0f} MB.")
        send_name = filename or path.name
        note = None
        timings: dict[str, float] = {}      # seconds per stage, so a slow send shows where the time went
        if getattr(self._backend, "name", "") == "neonize" and not hasattr(getattr(self._backend, "_client", None), "send_image"):
            note = "Sent as a document: this WhatsApp backend does not send photos."
        phone_lock = nullcontext() if self.settings.whatsapp_parallel_same_number else self._lock_for(self._phone_locks, phone)
        with phone_lock, self._send_slots:
            if not self.connected:
                raise WhatsAppError(503, "WhatsApp is not connected. Scan the QR code on the WhatsApp setup page (/v1/front-end/whatsapp), "
                                         "or run `python -m app.whatsapp login`.")
            report("checking")
            t0 = time.monotonic()
            try:
                present = self._is_on_whatsapp_cached(phone, bypass=bypass_number_cache)
            except Exception as exc:
                log.warning("WhatsApp number check failed", exc_info=True)
                raise WhatsAppError(502, "Could not check the number with WhatsApp; nothing was sent.") from exc
            if not present:
                raise WhatsAppError(422, "That number is not on WhatsApp. Nothing was sent.")
            timings["check"] = round(time.monotonic() - t0, 2)
            try:
                is_waha = getattr(self._backend, "name", "") == "waha"
                extra = {"progress": progress and report} if is_waha else {}
                if not is_waha:
                    report("sending")
                t0 = time.monotonic()
                message_id = self._backend.send(phone, path, (caption or None), "image", send_name, **extra)
                timings["send"] = round(time.monotonic() - t0, 2)
            except WhatsAppError:
                raise                                        # refused before anything was sent
            except Exception as exc:
                log.warning("WhatsApp image send to %s failed", mask(phone), exc_info=True)
                raise WhatsAppError(502, "Sending failed part-way. The image may or may not have arrived; check WhatsApp "
                                         "before sending it again (it is not retried automatically).", ambiguous=True) from exc
        log.info("Sent image %s (%d bytes) to %s in %.1fs (check %.1fs, send %.1fs)",
                 path.name, size, mask(phone), sum(timings.values()), timings.get("check", 0), timings.get("send", 0))
        return {"message_id": message_id, "to": phone, "sent_as": "image", "size": size, "note": note,
                "timings": timings}

    def send_text(self, chat_id: str, text: str) -> dict:
        """Send a plain text message to a chat id, at once (not queued). Raises WhatsAppError; never retries.

        `chat_id` is "9665…@c.us" for a phone, "120363…@g.us" for a group, or "123…@lid". A phone is
        checked against WhatsApp first, like a video send; groups and LIDs are not (there is no
        number to check). One text per chat at a time, like the other sends.
        """
        if not text or not text.strip():
            raise WhatsAppError(400, "The message text is empty")
        if len(text) > 20000:
            raise WhatsAppError(400, "The message text is longer than 20000 characters")
        chat_lock = self._lock_for(self._phone_locks, chat_id)
        with chat_lock, self._send_slots:
            if not self.connected:
                raise WhatsAppError(503, "WhatsApp is not connected. Scan the QR code on the WhatsApp setup page (/v1/front-end/whatsapp), "
                                         "or run `python -m app.whatsapp login`.")
            if chat_id.endswith("@c.us"):
                phone = chat_id[:-len("@c.us")]
                try:
                    present = self._is_on_whatsapp_cached(phone)
                except Exception as exc:
                    log.warning("WhatsApp number check failed", exc_info=True)
                    raise WhatsAppError(502, "Could not check the number with WhatsApp; nothing was sent.") from exc
                if not present:
                    raise WhatsAppError(422, "That number is not on WhatsApp. Nothing was sent.")
            try:
                message_id = self._backend.send_text(chat_id, text)
            except WhatsAppError:
                raise                                        # refused before anything was sent
            except Exception as exc:
                log.warning("WhatsApp text send to %s failed", mask(chat_id), exc_info=True)
                raise WhatsAppError(502, "Sending failed part-way. The text may or may not have arrived; check WhatsApp "
                                         "before sending it again (it is not retried automatically).", ambiguous=True) from exc
        shown = mask(chat_id[:-len("@c.us")]) if chat_id.endswith("@c.us") else chat_id
        log.info("Sent text (%d chars) to %s", len(text), shown)
        return {"message_id": message_id, "to": chat_id}

    def list_groups(self) -> list:
        """The groups this account is in, as [{"id", "name"}]. Raises WhatsAppError."""
        if not self.connected:
            raise WhatsAppError(503, "WhatsApp is not connected. Scan the QR code on the WhatsApp setup page (/v1/front-end/whatsapp), "
                                     "or run `python -m app.whatsapp login`.")
        try:
            return self._backend.list_groups()
        except WhatsAppError:
            raise
        except Exception as exc:
            log.warning("Listing WhatsApp groups failed", exc_info=True)
            raise WhatsAppError(502, "Could not list WhatsApp groups.") from exc


# --------------------------------------------------------------------------- command line


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.whatsapp", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    login = sub.add_parser("login", help="link this server to WhatsApp (QR code or pairing code in the terminal)")
    login.add_argument("--phone", help="your own number with country code: get a pairing code instead of a QR")
    login.add_argument("--timeout", type=int, help="seconds to wait (default 300)")
    sub.add_parser("logout", help="unlink this server from the phone and delete the saved session")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    service = WhatsAppService(settings)
    if args.command == "login":
        ok = service.login(args.timeout, args.phone)
        service.stop()
        return 0 if ok else 1
    ok = service.login(60)
    if not ok:
        print("Not connected, so there is nothing to log out of.", file=sys.stderr)
        service.stop()
        return 1
    service.logout()
    service.stop()
    if settings.whatsapp_backend != "waha":
        settings.whatsapp_session_path.unlink(missing_ok=True)
    print("Logged out and the saved session was deleted.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
