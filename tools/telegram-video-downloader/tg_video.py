#!/usr/bin/env python3
"""Download videos from Telegram groups and channels your own account has joined.

Command line version: run without arguments for the menu, or see --help.
app.py is the version with a graphical interface and reuses this module.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import re
import sys
import time
from pathlib import Path

from telethon import TelegramClient, errors, types, utils

CONFIG_DIR = Path.home() / ".tg-video-downloader"
CHUNK = 512 * 1024  # Telegram's largest request; resume offsets align to it
MAX_TRIES = 6
PAGE_SIZE = 20
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts", ".flv", ".wmv", ".3gp"}


class UserError(Exception):
    """A problem to show to the user without a traceback."""


# ---------- helpers ----------

def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def human_time(seconds: float) -> str:
    seconds = int(seconds)
    h, m, s = seconds // 3600, seconds % 3600 // 60, seconds % 60
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def safe_name(text: str, max_bytes: int = 150) -> str:
    """Make text usable as a file name on Windows, macOS and Linux."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]+', " ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    # File systems limit bytes, and one Khmer character takes three.
    return text.encode("utf-8", "ignore")[:max_bytes].decode("utf-8", "ignore").strip(" .")


def parse_selection(text: str, count: int) -> list[int]:
    """Turn '1,3,5-8' or 'all' into sorted zero-based indexes."""
    text = text.strip().lower()
    if text in ("a", "all", "*"):
        return list(range(count))
    chosen: set[int] = set()
    for part in filter(None, re.split(r"[,\s]+", re.sub(r"\s*-\s*", "-", text))):
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not match:
            raise UserError(f"មិនយល់ '{part}'។ ឧទាហរណ៍៖ 3 ឬ 1,4,7-10 ឬ all")
        first = int(match[1])
        last = int(match[2] or first)
        if not 1 <= first <= last <= count:
            raise UserError(f"'{part}' នៅក្រៅបញ្ជី (1-{count})")
        chosen.update(range(first - 1, last))
    if not chosen:
        raise UserError("មិនបានជ្រើសរើសវីដេអូណាមួយទេ")
    return sorted(chosen)


def parse_link(link: str) -> tuple[int | str, int]:
    """Return (chat, message id) from a t.me message link."""
    path = re.sub(r"^(https?://)?(www\.)?(t|telegram)\.me/", "", link.strip())
    path = path.split("?")[0].strip("/")
    # The optional middle number is a forum topic.
    if match := re.fullmatch(r"c/(\d+)/(?:\d+/)?(\d+)", path):
        return utils.get_peer_id(types.PeerChannel(int(match[1]))), int(match[2])
    if match := re.fullmatch(r"([A-Za-z]\w{3,})/(?:\d+/)?(\d+)", path):
        return match[1], int(match[2])
    raise UserError("Link មិនត្រឹមត្រូវ។ ត្រូវជា https://t.me/c/1234567890/55")


def is_video(msg) -> bool:
    if not msg.file or not msg.document or msg.gif or msg.sticker:
        return False
    if (msg.file.mime_type or "").startswith("video/"):
        return True
    return Path(msg.file.name or "").suffix.lower() in VIDEO_EXTS


def is_protected(chat, msg=None) -> bool:
    """True when saving is restricted by someone other than this account."""
    if getattr(chat, "creator", False):
        return False
    return bool(getattr(chat, "noforwards", False) or getattr(msg, "noforwards", False))


def video_title(msg) -> str:
    caption = (msg.message or "").strip().split("\n")[0]
    return msg.file.name or caption or msg.date.strftime("video %Y-%m-%d")


def target_path(folder: Path, msg) -> Path:
    # The sender chose this name, so treat it as text, never as a path.
    stem, ext = os.path.splitext(msg.file.name or "")
    stem = safe_name(stem or video_title(msg)) or "video"
    ext = safe_name(ext or msg.file.ext or "", 10) or "mp4"
    # The message id keeps names unique and in chat order.
    return folder / f"{msg.id:06d} {stem}.{ext}"


def chat_folder(out: Path, chat) -> Path:
    return out / (safe_name(utils.get_display_name(chat), 100) or f"chat {chat.id}")


# ---------- download ----------

class Progress:
    def __init__(self, label: str, total: int, start: int):
        self.label, self.total, self.start = label, total, start
        self.began = time.monotonic()
        self.last = 0.0

    def show(self, done: int) -> None:
        now = time.monotonic()
        if now - self.last < 0.3 and done < self.total:
            return
        self.last = now
        speed = (done - self.start) / max(now - self.began, 0.001)
        eta = human_time((self.total - done) / speed) if speed > 0 else "--"
        percent = done * 100 // max(self.total, 1)
        bar = ("#" * (percent // 5)).ljust(20, ".")
        line = (f"  {self.label} [{bar}] {percent}%  {human_size(done)}/{human_size(self.total)}"
                f"  {human_size(speed)}/s  ETA {eta}")
        print(f"\r{line:<95}", end="", flush=True)


async def fetch_file(client, msg, part: Path, on_progress=None) -> None:
    """Download msg into part, continuing from whatever is already there."""
    size = msg.file.size
    have = part.stat().st_size if part.exists() else 0
    have = 0 if have > size else have if have == size else have - have % CHUNK
    progress = Progress("", size, have)
    with open(part, "r+b" if part.exists() else "wb") as out:
        out.truncate(have)
        out.seek(have)
        if have < size:
            chunks = (size - have + CHUNK - 1) // CHUNK
            async for data in client.iter_download(
                    msg, offset=have, limit=chunks, request_size=CHUNK, file_size=size):
                out.write(data)
                have += len(data)
                progress.show(have)
                if on_progress:
                    on_progress(have)
    print()
    if have != size:
        raise ConnectionError(f"ទទួលបាន {have} byte ក្នុងចំណោម {size}")


async def download(client, chat, msg, folder: Path, label: str, on_progress=None) -> str:
    """Download one video. Returns 'done' or 'skipped'; raises on failure."""
    if is_protected(chat, msg):
        raise UserError("Admin បានបិទការ Save content លើវីដេអូនេះ")
    path = target_path(folder, msg)
    print(f"{label} {path.name}")
    if path.exists() and path.stat().st_size == msg.file.size:
        print("  មានរួចហើយ រំលង")
        return "skipped"
    folder.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")

    for attempt in range(1, MAX_TRIES + 1):
        try:
            if not client.is_connected():
                await client.connect()
            if attempt > 1:  # the file reference may have expired
                fresh = await client.get_messages(chat, ids=msg.id)
                if not fresh or not is_video(fresh):
                    raise UserError("វីដេអូនេះត្រូវបានលុបពី Telegram")
                if fresh.document.id != msg.document.id:
                    raise UserError("វីដេអូត្រូវបានប្តូរ។ ផ្ទុកបញ្ជីម្តងទៀត")
                msg = fresh
            await fetch_file(client, msg, part, on_progress)
            os.replace(part, path)
            return "done"
        except errors.FloodWaitError as err:
            if attempt == MAX_TRIES:
                raise
            print(f"\n  Telegram ឱ្យរង់ចាំ {err.seconds} វិនាទី...")
            await asyncio.sleep(err.seconds + 1)
        except (ConnectionError, asyncio.TimeoutError, errors.TimedOutError,
                errors.ServerError, errors.FileReferenceExpiredError) as err:
            if attempt == MAX_TRIES:
                raise
            wait = min(2 ** attempt, 30)
            print(f"\n  ដាច់ការតភ្ជាប់ ({err})។ បន្តវិញក្នុង {wait} វិនាទី...")
            await asyncio.sleep(wait)
    raise AssertionError("unreachable")


async def download_many(client, chat, videos, out: Path) -> bool:
    folder = chat_folder(out, chat)
    counts = {"done": 0, "skipped": 0}
    failed = []
    total = sum(v.file.size for v in videos)
    print(f"\n{len(videos)} វីដេអូ, {human_size(total)} -> {folder}\n")
    for number, msg in enumerate(videos, 1):
        try:
            counts[await download(client, chat, msg, folder, f"[{number}/{len(videos)}]")] += 1
        except OSError as err:
            # ConnectionError is an OSError too, but one file's trouble only.
            if not isinstance(err, (ConnectionError, TimeoutError)):
                raise UserError(f"សរសេរ File មិនបាន (Disk ពេញ?): {err}") from err
            failed.append((msg, err))
        except (UserError, errors.RPCError, asyncio.TimeoutError) as err:
            failed.append((msg, err))
        if failed and failed[-1][0] is msg:
            print(f"  បរាជ័យ: {failed[-1][1]}")
    print(f"\nជោគជ័យ {counts['done']} | មានរួច {counts['skipped']} | បរាជ័យ {len(failed)}")
    for msg, err in failed:
        print(f"  - #{msg.id}: {err}")
    if failed:
        print("ដំណើរការម្តងទៀត ដើម្បីបន្តតែវីដេអូដែលនៅខ្វះ។")
    return not failed


# ---------- Telegram ----------

def read_config() -> dict:
    try:
        return json.loads((CONFIG_DIR / "config.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def write_private(path: Path, data: dict) -> None:
    """Write JSON that only this user can read."""
    CONFIG_DIR.mkdir(mode=0o700, exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        json.dump(data, file)


def update_config(**values) -> None:
    """Merge values into the config; None removes a key."""
    merged = {**read_config(), **values}
    write_private(CONFIG_DIR / "config.json", {k: v for k, v in merged.items() if v is not None})


def saved_credentials() -> tuple[int, str] | None:
    config = read_config()
    api_id = os.environ.get("TG_API_ID") or config.get("api_id")
    api_hash = os.environ.get("TG_API_HASH") or config.get("api_hash")
    return (int(api_id), api_hash) if api_id and api_hash else None


def save_credentials(api_id: str, api_hash: str) -> tuple[int, str]:
    api_id, api_hash = api_id.strip(), api_hash.strip()
    if not api_id.isdigit() or not re.fullmatch(r"[0-9a-fA-F]{32}", api_hash):
        raise UserError("api_id ត្រូវជាលេខ ហើយ api_hash ត្រូវមាន 32 តួ")
    update_config(api_id=int(api_id), api_hash=api_hash)
    return int(api_id), api_hash


def forget_credentials() -> None:
    update_config(api_id=None, api_hash=None)


def load_credentials() -> tuple[int, str]:
    if saved := saved_credentials():
        return saved

    print("លើកដំបូង៖ យក api_id និង api_hash ពី https://my.telegram.org -> API development tools")
    return save_credentials(input("api_id: "), getpass.getpass("api_hash (មិនបង្ហាញពេលវាយ): "))


async def list_chats(client) -> list:
    return [d.entity async for d in client.iter_dialogs()
            if (d.is_group or d.is_channel) and not getattr(d.entity, "migrated_to", None)]


async def list_videos(client, chat, on_found=None) -> list:
    """All videos in the chat, oldest first, including ones sent as files."""
    if is_protected(chat):
        raise UserError("Admin នៃ Group នេះបានបិទការ Save content។ Tool នេះមិនរំលងការកំណត់នោះទេ")
    found = {}
    for kind in (types.InputMessagesFilterVideo(), types.InputMessagesFilterDocument()):
        async for msg in client.iter_messages(chat, filter=kind):
            if is_video(msg):
                found[msg.id] = msg
                print(f"\rកំពុងស្វែងរក... {len(found)} វីដេអូ", end="", flush=True)
                if on_found:
                    on_found(len(found))
    print()
    return [found[key] for key in sorted(found)]


def find_chat(chats: list, wanted: str):
    """Match a chat by id, username or part of its title."""
    wanted = wanted.strip().lstrip("@").lower()
    exact = [c for c in chats
             if wanted in (str(c.id), str(utils.get_peer_id(c)),
                           (getattr(c, "username", None) or "").lower(), c.title.lower())]
    matches = exact or [c for c in chats if wanted in c.title.lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise UserError(f"រកមិនឃើញ Group '{wanted}'")
    names = "\n".join(f"  {utils.get_peer_id(c)}  {c.title}" for c in matches)
    raise UserError(f"មានច្រើនជាងមួយ សូមប្រើលេខ ID៖\n{names}")


async def get_chat(client, ref: int | str):
    """Look up a group or channel by marked id or username."""
    try:
        chat = await client.get_entity(ref)
    except ValueError:
        # A fresh session only knows private chats once dialogs were loaded.
        await client.get_dialogs()
        try:
            chat = await client.get_entity(ref)
        except ValueError:
            raise UserError("រកមិនឃើញ Group។ គណនីរបស់អ្នកត្រូវតែជាសមាជិក") from None
    if not isinstance(chat, (types.Chat, types.Channel)):
        raise UserError("នេះមិនមែនជា Group ឬ Channel ទេ")
    return chat


async def download_link(client, link: str, out: Path) -> bool:
    chat_ref, msg_id = parse_link(link)
    chat = await get_chat(client, chat_ref)
    msg = await client.get_messages(chat, ids=msg_id)
    if not msg or not is_video(msg):
        raise UserError("Link នេះមិនមែនជាវីដេអូទេ")
    return await download_many(client, chat, [msg], out)


# ---------- menu ----------

def print_videos(videos: list, page: int) -> None:
    for i, msg in enumerate(videos[page * PAGE_SIZE:(page + 1) * PAGE_SIZE], page * PAGE_SIZE + 1):
        length = human_time(msg.file.duration) if msg.file.duration else "--"
        print(f"{i:>5}. {msg.date:%Y-%m-%d}  {length:>8}  {human_size(msg.file.size):>9}  "
              f"{safe_name(video_title(msg), 120)}")


async def video_menu(client, chat, out: Path) -> None:
    videos = await list_videos(client, chat)
    if not videos:
        print("គ្មានវីដេអូក្នុង Group នេះទេ")
        return
    page, pages = 0, (len(videos) - 1) // PAGE_SIZE + 1
    while True:
        print(f"\n== {chat.title} == {len(videos)} វីដេអូ, ទំព័រ {page + 1}/{pages}")
        print_videos(videos, page)
        choice = input("\nលេខ (3 ឬ 1,4,7-10) | all = ទាំងអស់ | n/p = ទំព័រ | b = ថយក្រោយ: ").strip().lower()
        if choice == "b":
            return
        if choice in ("n", "p"):
            page = (page + (1 if choice == "n" else -1)) % pages
            continue
        try:
            picked = [videos[i] for i in parse_selection(choice, len(videos))]
            await download_many(client, chat, picked, out)
        except UserError as err:
            print(f"! {err}")


async def main_menu(client, out: Path) -> None:
    chats = await list_chats(client)
    while True:
        print("\n== Group / Channel ==")
        for i, chat in enumerate(chats, 1):
            lock = "  [បិទការ Save]" if is_protected(chat) else ""
            print(f"{i:>4}. {chat.title}{lock}")
        choice = input("\nជ្រើសលេខ Group | បិទភ្ជាប់ Link វីដេអូ | q = ចេញ: ").strip()
        if choice.lower() == "q":
            return
        try:
            if "t.me/" in choice or "telegram.me/" in choice:
                await download_link(client, choice, out)
            elif choice.isdigit() and 1 <= int(choice) <= len(chats):
                await video_menu(client, chats[int(choice) - 1], out)
            else:
                print("! ជ្រើសរើសមិនត្រឹមត្រូវ")
        except (UserError, errors.RPCError) as err:
            print(f"! {err}")


async def run(args) -> int:
    CONFIG_DIR.mkdir(mode=0o700, exist_ok=True)
    api_id, api_hash = load_credentials()
    out = Path(args.out).expanduser()
    client = TelegramClient(str(CONFIG_DIR / "account"), api_id, api_hash)
    await client.start(
        phone=lambda: input("លេខទូរស័ព្ទ (ឧ. +85512345678): "),
        code_callback=lambda: input("លេខកូដពី Telegram: "),
        password=lambda: getpass.getpass("ពាក្យសម្ងាត់ 2FA: "),
    )
    try:
        if args.logout:
            await client.log_out()
            print("បាន Logout")
            return 0
        if args.link:
            results = [await download_link(client, link, out) for link in args.link]
            return 0 if all(results) else 1
        if not args.group:
            await main_menu(client, out)
            return 0
        chat = find_chat(await list_chats(client), args.group)
        videos = await list_videos(client, chat)
        if not videos:
            raise UserError("គ្មានវីដេអូក្នុង Group នេះទេ")
        if args.all or args.pick:
            picked = parse_selection("all" if args.all else args.pick, len(videos))
            return 0 if await download_many(client, chat, [videos[i] for i in picked], out) else 1
        for page in range((len(videos) - 1) // PAGE_SIZE + 1):
            print_videos(videos, page)
        return 0
    finally:
        await client.disconnect()


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # Khmer on Windows
    parser = argparse.ArgumentParser(description="ទាញយកវីដេអូពី Telegram Group ដែលអ្នកជាសមាជិក")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--link", nargs="+", help="Link វីដេអូ (https://t.me/c/123/45)")
    source.add_argument("--group", help="ឈ្មោះ, @username ឬ ID របស់ Group")
    source.add_argument("--logout", action="store_true", help="ចាកចេញពីគណនី")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--all", action="store_true", help="ទាញយកវីដេអូទាំងអស់ (ប្រើជាមួយ --group)")
    which.add_argument("--pick", help="លេខក្នុងបញ្ជី ឧ. 1,4,7-10 (ប្រើជាមួយ --group)")
    parser.add_argument("--out", default="downloads", help="Folder រក្សាទុក (default: downloads)")
    args = parser.parse_args()
    if (args.all or args.pick) and not args.group:
        parser.error("--all និង --pick ត្រូវប្រើជាមួយ --group")
    try:
        return asyncio.run(run(args))
    except (KeyboardInterrupt, EOFError):
        print("\nបានឈប់។ ដំណើរការម្តងទៀត ដើម្បីបន្តពីកន្លែងដដែល។")
        return 130
    except errors.ApiIdInvalidError:
        forget_credentials()
        print("\nError: api_id ឬ api_hash ខុស។ ដំណើរការម្តងទៀត ដើម្បីបញ្ចូលថ្មី។", file=sys.stderr)
        return 1
    except (UserError, errors.RPCError, ConnectionError) as err:
        print(f"\nError: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
