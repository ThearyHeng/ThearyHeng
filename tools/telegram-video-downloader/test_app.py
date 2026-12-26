"""App tests with a fake Telegram: login, group lookup, queue and the local server."""
import asyncio
import json
import os
import urllib.error
import urllib.request

import pytest
from telethon import errors, types

import app as app_module
import tg_video as tv
from test_tg_video import DATE, FakeClient, make_chat, make_msg

HASH = "a" * 32


class FakeTelegram(FakeClient):
    """One account with two groups; code 11111 then password 'pw' signs in."""

    signed_in = False
    size = 1000
    pause = 0

    def __init__(self, *args):
        super().__init__(os.urandom(self.size))
        self.group = make_chat()
        self.locked = types.Channel(id=6, title="Locked", photo=None, date=DATE, noforwards=True)
        self.messages = {i: make_msg(i, size=self.size, name=f"lesson {i}.mp4") for i in (1, 2, 3)}

    async def connect(self): pass
    async def disconnect(self): pass
    async def is_user_authorized(self): return type(self).signed_in
    async def get_me(self): return types.User(id=1, first_name="Boss")
    async def get_dialogs(self): return []

    async def send_code_request(self, phone):
        if phone != "+85512345678":
            raise errors.PhoneNumberInvalidError(None)

    async def sign_in(self, phone=None, code=None, password=None):
        if password is None:
            raise errors.SessionPasswordNeededError(None) if code == "11111" else errors.PhoneCodeInvalidError(None)
        if password != "pw":
            raise errors.PasswordHashInvalidError(None)
        type(self).signed_in = True

    async def log_out(self): type(self).signed_in = False

    async def iter_dialogs(self):
        for chat in (self.group, self.locked):
            yield type("Dialog", (), {"entity": chat, "is_group": True, "is_channel": True})

    async def iter_messages(self, chat, filter=None):
        for msg in reversed(list(self.messages.values())):
            yield msg

    async def get_entity(self, ref):
        if ref == tv.utils.get_peer_id(self.group):
            return self.group
        raise ValueError

    async def __call__(self, request):
        if request.hash == "joined":
            return types.ChatInviteAlready(self.group)
        return types.ChatInvite(title="x", photo=types.PhotoEmpty(1), participants_count=1, color=0)

    async def _call(self, *args, **kwargs):
        if self.pause:
            await REAL_SLEEP(self.pause)
        return await super()._call(*args, **kwargs)


REAL_SLEEP = asyncio.sleep


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(tv, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(app_module, "DEFAULT_OUT", tmp_path / "out")
    monkeypatch.setattr(FakeTelegram, "signed_in", False)
    return tmp_path


def signed_in_app(monkeypatch):
    monkeypatch.setattr(FakeTelegram, "signed_in", True)
    tv.save_credentials("1", HASH)
    return app_module.App(FakeTelegram)


def test_login_steps_and_errors(home):
    async def go():
        app = app_module.App(FakeTelegram)
        await app.connect()

        async def step(action, **data):
            result = await app.handle(action, data)
            return result["state"]["step"], "error" in result

        assert app.step == "credentials"
        assert await step("credentials", api_id="x", api_hash=HASH) == ("credentials", True)
        assert await step("credentials", api_id=" 123 ", api_hash=HASH) == ("phone", False)
        assert await step("phone", phone="12") == ("phone", True)
        assert await step("phone", phone="+855 12 345 678") == ("code", False)
        assert await step("code", code="0") == ("code", True)
        assert await step("code", code="11 111") == ("password", False)
        assert await step("password", password="no") == ("password", True)
        assert await step("password", password="pw") == ("ready", False)
        assert app.me == "Boss"
        assert await step("logout") == ("phone", False)
    asyncio.run(go())
    assert (home / "config" / "config.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("text, focus", [
    ("my", None), ("5", None), ("-1000000000005", None), ("https://t.me/c/5", None), ("https://t.me/c/5/2", 2),
    ("https://t.me/+joined", None), ("https://web.telegram.org/a/#-1000000000005", None),
    ("https://web.telegram.org/k/#-5", None)])
def test_open_group_by_anything(monkeypatch, text, focus):
    async def go():
        app = signed_in_app(monkeypatch)
        await app.connect()
        result = await app.handle("open", {"text": text})
        assert result["chat"]["title"] == "My: Group" and result["focus"] == focus
        assert [v["id"] for v in result["videos"]] == [3, 2, 1]
        json.dumps(result)
    asyncio.run(go())


@pytest.mark.parametrize("text", ["", "nope", "locked", "https://t.me/+other", "https://t.me/c/99/1"])
def test_open_reports_problems(monkeypatch, text):
    async def go():
        app = signed_in_app(monkeypatch)
        await app.connect()
        result = await app.handle("open", {"text": text})
        assert result["error"] and "videos" not in result
    asyncio.run(go())


def test_download_one_then_all(monkeypatch, home):
    async def go():
        app = signed_in_app(monkeypatch)
        await app.connect()
        chat = (await app.handle("open", {"text": "my"}))["chat"]["id"]
        await app.handle("download", {"chat": chat, "ids": [2]})
        await app.worker
        folder = home / "out" / "My Group"
        assert [p.name for p in folder.iterdir()] == ["000002 lesson 2.mp4"]
        await app.handle("download", {"chat": chat, "ids": [1, 2, 3]})
        assert app.items[chat, 2]["status"] == "skipped"  # at once, so Stop cannot lose it
        await app.worker
        assert {i["id"]: i["status"] for i in app.state()["items"]} == {1: "done", 2: "skipped", 3: "done"}
        assert len(list(folder.iterdir())) == 3
        assert all(v["saved"] for v in (await app.handle("open", {"text": "my"}))["videos"])
    asyncio.run(go())


def test_stop_and_continue(monkeypatch):
    monkeypatch.setattr(FakeTelegram, "size", tv.CHUNK * 4)
    monkeypatch.setattr(FakeTelegram, "pause", 0.02)

    async def go():
        app = signed_in_app(monkeypatch)
        await app.connect()
        chat = (await app.handle("open", {"text": "my"}))["chat"]["id"]
        await app.handle("download", {"chat": chat, "ids": [1, 2]})
        while not app.items[chat, 1]["done"]:
            await REAL_SLEEP(0.005)
        state = (await app.handle("stop", {}))["state"]
        assert [i["status"] for i in state["items"]] == ["stopped", "stopped"] and not state["running"]
        await app.handle("download", {"chat": chat, "ids": [1, 2]})
        await app.worker
        assert [i["status"] for i in app.items.values()] == ["done", "done"]
        assert app.client.offsets.count(0) == 2  # the first file resumed, not restarted
    asyncio.run(go())


def test_full_disk_stops_the_queue(monkeypatch):
    async def full(*args):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(tv, "download", full)

    async def go():
        app = signed_in_app(monkeypatch)
        await app.connect()
        chat = (await app.handle("open", {"text": "my"}))["chat"]["id"]
        await app.handle("download", {"chat": chat, "ids": [1, 2]})
        await app.worker
        assert [i["status"] for i in app.items.values()] == ["failed", "stopped"]
    asyncio.run(go())


def test_folder(monkeypatch, home):
    async def go():
        app = signed_in_app(monkeypatch)
        assert "error" in await app.handle("folder", {"path": "relative"})
        assert "error" not in await app.handle("folder", {"path": str(home / "ថ្មី")})
        assert app_module.App().out == home / "ថ្មី" and tv.saved_credentials() == (1, HASH)
    asyncio.run(go())


def test_server_needs_token(monkeypatch):
    async def go():
        app = signed_in_app(monkeypatch)
        server = app_module.make_server(app, asyncio.get_running_loop(), "secret")
        app_module.threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/"

        def call(token):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(urllib.request.Request(url + "api/state", b"{}", {"X-Token": token})) as reply:
                return json.load(reply)

        assert (await asyncio.to_thread(call, "secret"))["state"]["step"] == "credentials"
        with pytest.raises(urllib.error.HTTPError) as err:
            await asyncio.to_thread(call, "wrong")
        assert err.value.code == 403
        tv.write_private(app_module.LOCK, {"url": url, "token": "secret"})
        assert await asyncio.to_thread(app_module.running_instance) == url + "#secret"
        server.shutdown()
        server.server_close()
        assert await asyncio.to_thread(app_module.running_instance) is None
    monkeypatch.setattr(app_module, "LOCK", tv.CONFIG_DIR / "app.json")
    asyncio.run(go())
