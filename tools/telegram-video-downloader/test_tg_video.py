"""Offline tests: real Telethon message objects and download iterator, fake server."""
import asyncio
import datetime
import os

import pytest
from telethon import TelegramClient, errors, types
from telethon.sessions import MemorySession

import tg_video as tv

DATE = datetime.datetime(2026, 1, 2, tzinfo=datetime.timezone.utc)


def make_msg(msg_id=7, size=1000, name="clip.mp4", mime="video/mp4", caption="", **extra):
    attrs = [types.DocumentAttributeFilename(name)] if name else []
    if mime.startswith("video/"):
        attrs.append(types.DocumentAttributeVideo(duration=65, w=1, h=1))
    doc = types.Document(id=msg_id * 10, access_hash=1, file_reference=b"r", date=DATE,
                         mime_type=mime, size=size, dc_id=0, attributes=attrs)
    return types.Message(id=msg_id, peer_id=types.PeerChannel(5), date=DATE, message=caption,
                         media=types.MessageMediaDocument(document=doc), **extra)


def make_chat(**extra):
    return types.Channel(id=5, title="My: Group", photo=types.ChatPhotoEmpty(), date=DATE, **extra)


class FakeClient(TelegramClient):
    """Serves file bytes from memory; optionally fails at given request numbers."""

    def __init__(self, content, msg=None, fail_at=(), error=ConnectionError("cut")):
        super().__init__(MemorySession(), 1, "x")
        self.content, self.msg, self.fail_at, self.error = content, msg, fail_at, error
        self.offsets = []

    def is_connected(self):
        return True

    async def get_messages(self, chat, ids=None):
        return self.msg

    async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        self.offsets.append(request.offset)
        if len(self.offsets) in self.fail_at:
            raise self.error
        data = self.content[request.offset:request.offset + request.limit]
        return types.upload.File(type=types.storage.FileMp4(), mtime=0, bytes=data)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def instant(_):
        return None
    monkeypatch.setattr(tv.asyncio, "sleep", instant)


def fetch(content, tmp_path, part=None, **kwargs):
    async def go():
        msg = make_msg(size=len(content))
        client = FakeClient(content, msg, **kwargs)
        if part is not None:
            (tmp_path / "000007 clip.mp4.part").write_bytes(part)
        result = await tv.download(client, make_chat(), msg, tmp_path, "[1/1]")
        return result, client
    return asyncio.run(go())


@pytest.mark.parametrize("size", [1, tv.CHUNK, tv.CHUNK + 1, tv.CHUNK * 4, tv.CHUNK * 5 + 123])
def test_download_exact_bytes(tmp_path, size):
    content = os.urandom(size)
    assert fetch(content, tmp_path)[0] == "done"
    assert [p.name for p in tmp_path.iterdir()] == ["000007 clip.mp4"]
    assert (tmp_path / "000007 clip.mp4").read_bytes() == content


@pytest.mark.parametrize("have", [0, 100, tv.CHUNK, tv.CHUNK * 2, tv.CHUNK * 2 + 5, tv.CHUNK * 4, tv.CHUNK * 9])
def test_resume_from_part(tmp_path, have):
    content = os.urandom(tv.CHUNK * 4)
    _, client = fetch(content, tmp_path, part=(content + os.urandom(tv.CHUNK * 5))[:have])
    assert (tmp_path / "000007 clip.mp4").read_bytes() == content
    if tv.CHUNK * 2 <= have < tv.CHUNK * 4:
        assert client.offsets == [tv.CHUNK * 2, tv.CHUNK * 3]


@pytest.mark.parametrize("error", [ConnectionError("cut"), errors.FloodWaitError(None, capture=3)])
def test_retry_continues_where_it_stopped(tmp_path, error):
    content = os.urandom(tv.CHUNK * 5 + 9)
    _, client = fetch(content, tmp_path, fail_at=(3, 5), error=error)
    assert (tmp_path / "000007 clip.mp4").read_bytes() == content
    assert client.offsets.count(0) == 1


def test_existing_file_is_skipped(tmp_path):
    content = b"x" * 50
    fetch(content, tmp_path)
    result, client = fetch(content, tmp_path)
    assert result == "skipped" and client.offsets == []


def test_one_failure_does_not_stop_the_rest(tmp_path):
    async def go():
        client = FakeClient(b"y" * 1000)
        videos = [make_msg(1), make_msg(2, noforwards=True), make_msg(3)]
        return await tv.download_many(client, make_chat(), videos, tmp_path)
    assert asyncio.run(go()) is False
    assert sorted(p.name for p in (tmp_path / "My Group").iterdir()) == ["000001 clip.mp4", "000003 clip.mp4"]


def test_protection():
    assert tv.is_protected(make_chat(noforwards=True))
    assert not tv.is_protected(make_chat(noforwards=True, creator=True))
    assert not tv.is_protected(make_chat())


def test_selection():
    assert tv.parse_selection("3", 5) == [2]
    assert tv.parse_selection("1, 3 - 5 3", 5) == [0, 2, 3, 4]
    assert tv.parse_selection("ALL", 3) == [0, 1, 2]
    for bad in ("", "0", "6", "4-2", "x"):
        with pytest.raises(tv.UserError):
            tv.parse_selection(bad, 5)


def test_links():
    assert tv.parse_link("https://t.me/c/1234567890/55") == (-1001234567890, 55)
    assert tv.parse_link("t.me/c/1234567890/9/55?single") == (-1001234567890, 55)
    assert tv.parse_link("https://t.me/somegroup/12") == ("somegroup", 12)
    for bad in ("https://t.me/+AbCdEf", "https://example.com/c/1/2"):
        with pytest.raises(tv.UserError):
            tv.parse_link(bad)


def test_video_detection():
    assert tv.is_video(make_msg())
    assert tv.is_video(make_msg(name="film.mkv", mime="application/octet-stream"))
    assert not tv.is_video(make_msg(name="a.pdf", mime="application/pdf"))
    assert not tv.is_video(types.Message(id=1, peer_id=types.PeerChannel(5), date=DATE, message="hi"))


def test_file_names(tmp_path):
    assert tv.target_path(tmp_path, make_msg(name='a/b:c?.mkv')).name == "000007 a b c.mkv"
    assert tv.target_path(tmp_path, make_msg(name=None, caption="មេរៀន 1\nx")).name == "000007 មេរៀន 1.mp4"
    assert len(tv.target_path(tmp_path, make_msg(name="ក" * 300 + ".mp4")).name.encode()) < 200


def test_find_chat():
    chats = [make_chat(), types.Channel(id=6, title="Other", photo=None, date=DATE, username="oth")]
    assert tv.find_chat(chats, "@OTH").id == 6
    assert tv.find_chat(chats, "-1000000000005").id == 5
    assert tv.find_chat(chats, "my").id == 5
    with pytest.raises(tv.UserError):
        tv.find_chat(chats, "nope")


def test_menu_single_then_all(tmp_path, monkeypatch):
    videos = [make_msg(1), make_msg(2), make_msg(3)]
    async def fake_list(client, chat):
        return videos
    monkeypatch.setattr(tv, "list_videos", fake_list)
    folder, seen = tmp_path / "My Group", []
    answers = iter(["2", "all", "b"])
    def answer(_):
        seen.append(len(list(folder.iterdir())) if folder.exists() else 0)
        return next(answers)
    monkeypatch.setattr("builtins.input", answer)
    async def go():
        await tv.video_menu(FakeClient(b"z" * 1000), make_chat(), tmp_path)
    asyncio.run(go())
    assert seen == [0, 1, 3]
