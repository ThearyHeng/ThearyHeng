#!/usr/bin/env python3
"""Telegram video downloader with a graphical interface in the browser.

A small web server on 127.0.0.1 serves index.html and a JSON API. Every API
call needs a random token, so other web pages and users cannot reach the
Telegram session.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import traceback
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from telethon import TelegramClient, errors, types, utils
from telethon.tl.functions.messages import CheckChatInviteRequest

import tg_video as tv
from tg_video import UserError

PAGE = Path(__file__).with_name("index.html")
LOCK = tv.CONFIG_DIR / "app.json"
DEFAULT_OUT = Path.home() / "Downloads" / "Telegram Videos"

MESSAGES = {
    errors.PhoneNumberInvalidError: "លេខទូរស័ព្ទមិនត្រឹមត្រូវ។ វាយជាមួយលេខកូដប្រទេស ឧ. +85512345678",
    errors.PhoneNumberUnoccupiedError: "លេខនេះមិនទាន់មានគណនី Telegram ទេ",
    errors.PhoneNumberBannedError: "លេខនេះត្រូវបាន Telegram បិទ",
    errors.PhoneCodeInvalidError: "លេខកូដខុស។ មើលលេខកូដចុងក្រោយក្នុង Telegram ម្តងទៀត",
    errors.PasswordHashInvalidError: "ពាក្យសម្ងាត់ខុស",
    errors.InviteHashExpiredError: "Link អញ្ជើញនេះផុតកំណត់ហើយ",
    errors.InviteHashInvalidError: "Link អញ្ជើញនេះមិនត្រឹមត្រូវ",
}


def explain(err: BaseException) -> str:
    if isinstance(err, errors.FloodWaitError):
        return f"Telegram ឱ្យរង់ចាំ {tv.human_time(err.seconds)} មុនសាកម្តងទៀត"
    if type(err) in MESSAGES:
        return MESSAGES[type(err)]
    if isinstance(err, (ConnectionError, TimeoutError, asyncio.TimeoutError)):
        return "ភ្ជាប់ទៅ Telegram មិនបាន។ ពិនិត្យអ៊ីនធឺណិត"
    return str(err) or type(err).__name__


class App:
    """All state. Every method runs on the asyncio loop."""

    def __init__(self, make_client=TelegramClient):
        self.make_client = make_client
        self.client = None
        self.step = "credentials"  # credentials, offline, phone, code, password, ready
        self.phone = ""
        self.me = ""
        self.chats: dict[int, object] = {}
        self.videos: dict[int, dict[int, object]] = {}
        self.found = 0
        self.items: dict[tuple[int, int], dict] = {}
        self.worker = None
        self.out = Path(tv.read_config().get("out") or DEFAULT_OUT)

    # ----- login -----

    async def connect(self) -> None:
        credentials = tv.saved_credentials()
        if not credentials:
            self.step = "credentials"
            return
        await self.disconnect()
        self.step = "offline"
        tv.CONFIG_DIR.mkdir(mode=0o700, exist_ok=True)
        self.client = self.make_client(str(tv.CONFIG_DIR / "account"), *credentials)
        await self.client.connect()
        if await self.client.is_user_authorized():
            await self.signed_in()
        else:
            self.step = "phone"

    async def disconnect(self) -> None:
        if self.client:
            await self.client.disconnect()
            self.client = None

    async def signed_in(self) -> None:
        self.me = utils.get_display_name(await self.client.get_me())
        self.step = "ready"

    async def do_retry(self, data) -> None:
        await self.connect()

    async def do_credentials(self, data) -> None:
        tv.save_credentials(data["api_id"], data["api_hash"])
        await self.connect()

    async def do_change_credentials(self, data) -> None:
        await self.disconnect()
        tv.forget_credentials()
        self.step = "credentials"

    async def do_phone(self, data) -> None:
        self.phone = re.sub(r"[^\d+]", "", data["phone"])
        try:
            await self.client.send_code_request(self.phone)
        except errors.ApiIdInvalidError:
            await self.do_change_credentials({})
            raise UserError("api_id ឬ api_hash ខុស។ ចម្លងវាម្តងទៀតពី my.telegram.org") from None
        self.step = "code"

    async def do_change_phone(self, data) -> None:
        self.step = "phone"

    async def do_code(self, data) -> None:
        try:
            await self.client.sign_in(self.phone, re.sub(r"\D", "", data["code"]))
        except errors.SessionPasswordNeededError:
            self.step = "password"
            return
        except errors.PhoneCodeExpiredError:
            self.step = "phone"
            raise UserError("លេខកូដផុតកំណត់។ ស្នើលេខកូដថ្មី") from None
        await self.signed_in()

    async def do_password(self, data) -> None:
        await self.client.sign_in(password=data["password"])
        await self.signed_in()

    async def do_logout(self, data) -> None:
        await self.do_stop({})
        await self.client.log_out()
        self.client = None
        self.chats, self.videos, self.items = {}, {}, {}
        await self.connect()

    # ----- groups and videos -----

    def describe_chat(self, chat) -> dict:
        return {"id": utils.get_peer_id(chat), "title": chat.title, "protected": tv.is_protected(chat)}

    async def do_chats(self, data) -> dict:
        self.chats = {utils.get_peer_id(c): c for c in await tv.list_chats(self.client)}
        return {"chats": [self.describe_chat(c) for c in self.chats.values()]}

    async def resolve(self, text: str):
        """Find a chat from a link, id, username or title. Returns (chat, message id or None)."""
        text = text.strip()
        if invite := re.search(r"(?:\.me/(?:\+|joinchat/)|join\?invite=)([\w-]+)", text):
            result = await self.client(CheckChatInviteRequest(invite[1]))
            if not isinstance(result, types.ChatInviteAlready):
                raise UserError("អ្នកមិនទាន់ចូល Group នេះទេ។ ចូលក្នុង Telegram សិន រួចសាកម្តងទៀត")
            return result.chat, None
        if web := re.search(r"web\.telegram\.org/.*#(-?\d+|@\w+)", text):
            text = web[1]
        elif re.search(r"(?:t|telegram)\.me/", text):
            if private := re.search(r"\.me/c/(\d+)/?$", text):
                return await tv.get_chat(self.client, utils.get_peer_id(types.PeerChannel(int(private[1])))), None
            if public := re.search(r"\.me/([A-Za-z]\w{3,})/?$", text):
                return await tv.get_chat(self.client, public[1]), None
            ref, msg_id = tv.parse_link(text)
            return await tv.get_chat(self.client, ref), msg_id
        if not text:
            raise UserError("បញ្ចូល Link ឬឈ្មោះ Group សិន")
        if not self.chats:
            await self.do_chats({})
        for chat in self.chats.values():
            if text.lstrip("-") == str(chat.id):
                return chat, None
        try:
            return tv.find_chat(list(self.chats.values()), text), None
        except UserError:
            if text.startswith("@"):
                return await tv.get_chat(self.client, text), None
            raise

    async def do_open(self, data) -> dict:
        """List the videos of one chat, given by id or by anything resolve() accepts."""
        focus = None
        chat = self.chats.get(data.get("id"))
        if chat is None:
            chat, focus = await self.resolve(data.get("text", ""))
        self.found = 0

        def on_found(count):
            self.found = count

        videos = await tv.list_videos(self.client, chat, on_found)
        info = self.describe_chat(chat)
        self.chats[info["id"]] = chat
        self.videos[info["id"]] = {m.id: m for m in videos}
        rows = []
        for msg in reversed(videos):  # newest first, as in Telegram
            rows.append({
                "id": msg.id, "title": tv.video_title(msg), "size": msg.file.size,
                "date": msg.date.strftime("%Y-%m-%d"),
                "length": tv.human_time(msg.file.duration) if msg.file.duration else "",
                "saved": self.is_saved(chat, msg),
            })
        return {"chat": info, "videos": rows, "focus": focus}

    def is_saved(self, chat, msg) -> bool:
        path = tv.target_path(tv.chat_folder(self.out, chat), msg)
        return path.exists() and path.stat().st_size == msg.file.size

    # ----- downloads -----

    async def do_download(self, data) -> None:
        chat_id = data["chat"]
        for msg_id in data["ids"]:
            key, msg = (chat_id, msg_id), self.videos[chat_id][msg_id]
            old = self.items.pop(key, None)
            if old and old["status"] in ("queued", "active"):
                self.items[key] = old
                continue
            saved = self.is_saved(self.chats[chat_id], msg)
            self.items[key] = {"chat": chat_id, "id": msg_id, "size": msg.file.size, "done": 0,
                               "status": "skipped" if saved else "queued", "error": ""}
        if not self.worker or self.worker.done():
            self.worker = asyncio.create_task(self.work())

    async def work(self) -> None:
        while key := next((k for k, i in self.items.items() if i["status"] == "queued"), None):
            item = self.items[key]
            chat, msg = self.chats[key[0]], self.videos[key[0]][key[1]]
            item["status"] = "active"

            def on_progress(done, item=item):
                item["done"] = done

            try:
                item["status"] = await tv.download(
                    self.client, chat, msg, tv.chat_folder(self.out, chat), "*", on_progress)
                item["done"] = item["size"]
            except asyncio.CancelledError:
                item["status"] = "stopped"
                raise
            except Exception as err:
                item["status"], item["error"] = "failed", explain(err)
                if isinstance(err, OSError) and not isinstance(err, (ConnectionError, TimeoutError)):
                    # A full or read-only disk would fail every other file as well.
                    item["error"] = f"សរសេរ File មិនបាន៖ {err.strerror}"
                    self.drop_queue()

    def drop_queue(self) -> None:
        for item in self.items.values():
            if item["status"] == "queued":
                item["status"] = "stopped"

    async def do_stop(self, data) -> None:
        self.drop_queue()
        if self.worker and not self.worker.done():
            self.worker.cancel()
            await asyncio.wait([self.worker])

    async def do_folder(self, data) -> None:
        path = Path(data["path"].strip()).expanduser()
        if not data["path"].strip() or not path.is_absolute():
            raise UserError("វាយ Path ពេញ ឧ. ~/Movies/Telegram")
        if self.worker and not self.worker.done():
            raise UserError("បញ្ឈប់ការដោនឡូតសិន មុនប្តូរ Folder")
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            raise UserError(f"ប្រើ Folder នេះមិនបាន៖ {err.strerror}") from err
        self.out = path
        tv.update_config(out=str(path))

    async def do_reveal(self, data) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(self.out)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(self.out)])

    async def do_state(self, data) -> dict:
        return {}

    def state(self) -> dict:
        return {"step": self.step, "me": self.me, "phone": self.phone, "found": self.found,
                "out": str(self.out), "items": list(self.items.values()),
                "running": bool(self.worker and not self.worker.done())}

    async def handle(self, action: str, data: dict) -> dict:
        method = getattr(self, f"do_{action}", None)
        if method is None:
            return {"error": "unknown action"}
        result = {}
        try:
            result = await method(data) or {}
        except (UserError, errors.RPCError, OSError, asyncio.TimeoutError) as err:
            result = {"error": explain(err)}
            if isinstance(err, errors.UnauthorizedError):
                self.step = "phone"  # the session was ended from another device
        except Exception as err:
            traceback.print_exc()
            result = {"error": explain(err)}
        return {**result, "state": self.state()}


def make_server(app: App, loop, token: str, port: int = 0) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/":
                self.reply(200, PAGE.read_bytes(), "text/html")
            else:
                self.reply(404, b"", "text/plain")

        def do_POST(self):
            given = self.headers.get("X-Token", "").encode()
            if not secrets.compare_digest(given, token.encode()) or not self.path.startswith("/api/"):
                self.reply(403, b"{}", "application/json")
                return
            data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            future = asyncio.run_coroutine_threadsafe(app.handle(self.path[5:], data), loop)
            body = json.dumps(future.result(), ensure_ascii=False).encode()
            try:
                self.reply(200, body, "application/json")
            except (BrokenPipeError, ConnectionResetError):
                pass  # the page was closed

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server


def running_instance() -> str | None:
    """URL of an app that is already open, because two cannot share one session."""
    try:
        saved = json.loads(LOCK.read_text())
        request = urllib.request.Request(saved["url"] + "api/state", b"{}", {"X-Token": saved["token"]})
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with direct.open(request, timeout=3):
            return f"{saved['url']}#{saved['token']}"
    except (OSError, ValueError, KeyError):
        return None


async def serve() -> None:
    app, token = App(), secrets.token_urlsafe(24)
    server = make_server(app, asyncio.get_running_loop(), token)
    url = f"http://127.0.0.1:{server.server_port}/"
    tv.write_private(LOCK, {"url": url, "token": token})
    try:
        await app.connect()
    except Exception as err:
        print(explain(err))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"\nApp បើកហើយ៖ {url}#{token}\nទុកបង្អួចនេះឱ្យបើក។ ចុច Ctrl+C ដើម្បីបិទ App។\n")
    webbrowser.open(f"{url}#{token}")
    try:
        await asyncio.Event().wait()
    finally:
        await app.do_stop({})
        await app.disconnect()
        LOCK.unlink()


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if url := running_instance():
        print("App បើករួចហើយ")
        webbrowser.open(url)
        return
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        print("\nបានបិទ App")


if __name__ == "__main__":
    main()
