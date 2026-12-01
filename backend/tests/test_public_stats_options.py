"""Public page: stats tiles/sections, death counter, chat history paging, SkinsRestorer heads."""
import asyncio
import base64
import gzip
import hashlib
import io
import json
import os
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from app import api, playerstats, skins
from app.api import _public_stats, chat_page
from app.manager import ServerInstance
from app.models import STATS_SECTIONS, STATS_TILES, PublicPageSettings
from tests.test_public_page import _config, _instance


# ---------------------------------------------------------------- settings

def test_new_options_default_to_the_old_behaviour():
    page = PublicPageSettings()
    assert page.deaths and page.chat_history == 50
    assert page.stats_tiles == {k: True for k in STATS_TILES}
    assert page.stats_sections == {k: True for k in STATS_SECTIONS}


def test_toggles_are_completed_and_chat_history_checked():
    page = PublicPageSettings(stats_tiles={"deaths": False, "nonsense": False}, chat_history=7)
    assert page.stats_tiles["deaths"] is False and page.stats_tiles["jumps"] is True
    assert "nonsense" not in page.stats_tiles
    assert page.chat_history == 50  # not one of the choices → default
    assert PublicPageSettings(chat_history=0).chat_history == 0


def test_settings_patch_merges_single_toggles(monkeypatch):
    cfg = _config()
    inst = SimpleNamespace(cfg=cfg)
    monkeypatch.setattr(api, "manager", SimpleNamespace(save_server=lambda c: None), raising=False)
    monkeypatch.setattr(api, "inst_or_404", lambda sid: inst)
    asyncio.run(api.public_page_set("srv1", api.PublicPageBody(stats_tiles={"jumps": False}), ""))
    state = asyncio.run(api.public_page_set("srv1", api.PublicPageBody(stats_sections={"dropped": False},
                                                                        chat_history=0, deaths=False), ""))
    assert state["stats_tiles"]["jumps"] is False and state["stats_tiles"]["deaths"] is True
    assert state["stats_sections"]["dropped"] is False and state["stats_sections"]["mined"] is True
    assert state["chat_history"] == 0 and state["deaths"] is False
    with pytest.raises(api.HTTPException):
        asyncio.run(api.public_page_set("srv1", api.PublicPageBody(chat_history=33), ""))


# ---------------------------------------------------------------- player statistics

def test_hidden_tiles_and_sections_are_not_sent():
    data = playerstats._normalize({
        "minecraft:custom": {"minecraft:deaths": 3, "minecraft:jump": 9, "minecraft:time_since_death": 200},
        "minecraft:mined": {f"minecraft:block_{i}": i + 1 for i in range(30)},
        "minecraft:dropped": {"minecraft:dirt": 4},
    })
    assert len(data["top"]["mined"]) == 30  # whole list – the page searches it
    tiles = {k: True for k in STATS_TILES} | {"deaths": False, "time_since_death": False}
    sections = {k: True for k in STATS_SECTIONS} | {"dropped": False}
    out = playerstats.filter_for_page(data, tiles, sections)
    assert "deaths" not in out and "time_since_death_seconds" not in out and out["jumps"] == 9
    assert "dropped" not in out["top"] and "mined" in out["top"]
    assert "deaths" not in out["tiles"] and "jumps" in out["tiles"]


def test_death_counter_can_be_hidden(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "manager", SimpleNamespace(proxy=None), raising=False)
    shown = _public_stats(_instance(tmp_path))
    assert shown["online"][0]["deaths"] == 0
    hidden = _public_stats(_instance(tmp_path, deaths=False))
    assert hidden["online"][0]["deaths"] is None and all(p["deaths"] is None for p in hidden["offline"])


# ---------------------------------------------------------------- chat history

def test_chat_is_cut_to_the_chosen_history(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "manager", SimpleNamespace(proxy=None), raising=False)
    inst = _instance(tmp_path, chat_history=100)
    inst.chat = [{"seq": i, "t": float(i), "name": "A", "text": str(i)} for i in range(50)]
    assert len(_public_stats(inst)["chat"]) == 50


def test_chat_pages_go_back_in_steps():
    entries = [(float(i // 2), "A", f"m{i}") for i in range(130)]  # two messages per second
    first = chat_page(entries, 0, None, 0, 50)
    assert [m["text"] for m in first["messages"]] == [f"m{i}" for i in range(80, 130)] and first["more"]
    oldest = first["messages"][0]
    same = sum(1 for m in first["messages"] if m["t"] == oldest["t"])
    second = chat_page(entries, 0, oldest["t"], same, 50)
    assert [m["text"] for m in second["messages"]] == [f"m{i}" for i in range(30, 80)] and second["more"]
    third = chat_page(entries, 0, second["messages"][0]["t"], 2, 50)
    assert [m["text"] for m in third["messages"]] == [f"m{i}" for i in range(0, 30)] and not third["more"]


def test_chat_pages_respect_the_history_limit():
    entries = [(float(i), "A", f"m{i}") for i in range(300)]
    page = chat_page(entries, 100, 250.0, 1, 50)  # the visitor already has m250
    assert [m["text"] for m in page["messages"]] == [f"m{i}" for i in range(200, 250)] and not page["more"]


def test_chat_archive_reads_every_log(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    with gzip.open(logs / "2026-11-20-1.log.gz", "wt") as fh:
        fh.write("".join(f"[10:00:{i:02d}] [Server thread/INFO]: <Steve> old {i}\n" for i in range(60)))
    (logs / "latest.log").write_text("[11:00:00] [Server thread/INFO]: <Alex> newest\n")
    os.utime(logs / "latest.log", (time.time(), time.time()))
    inst = object.__new__(ServerInstance)
    inst.cfg = SimpleNamespace(id="s1")
    inst.online = {}
    inst.players_store = SimpleNamespace(data={"known": {}})
    monkeypatch.setattr(ServerInstance, "dir", property(lambda self: tmp_path))
    entries = inst.chat_archive()
    texts = [text for _, _, text in entries]
    assert texts[0] == "old 0" and texts[-1] == "newest" and len(texts) == 61


# ---------------------------------------------------------------- SkinsRestorer heads

def _skin_png(color):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    for x in range(8, 16):
        for y in range(8, 16):
            img.putpixel((x, y), color)
    img.putpixel((40, 8), (255, 255, 255, 255))  # hat layer pixel over the face's top-left corner
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _value(url):
    return base64.b64encode(json.dumps({"textures": {"SKIN": {"url": url}}}).encode()).decode()


def _sr(tmp_path, player_uuid, ident, kind, variant=None):
    d = tmp_path / "plugins" / "SkinsRestorer"
    (d / "players").mkdir(parents=True)
    (d / "skins").mkdir()
    (d / "players" / f"{player_uuid}.player").write_text(json.dumps(
        {"uniqueId": player_uuid, "skinIdentifier": {"identifier": ident, "skinVariant": variant, "type": kind},
         "dataVersion": 2}))
    return d / "skins"


UID = "5f3c9a51-0f3e-3b8f-9d8b-6a0c9c2a7f10"


def test_player_skin_from_skinsrestorer(tmp_path):
    premium = "069a79f4-44e9-4726-a5be-fca90e38aaf5"
    s = _sr(tmp_path, UID, premium, "PLAYER")
    (s / f"{premium}.playerskin").write_text(json.dumps({"value": _value("http://textures.minecraft.net/texture/abc")}))
    assert skins.skin_texture_url(tmp_path, UID) == "https://textures.minecraft.net/texture/abc"


def test_custom_and_url_skins(tmp_path):
    s = _sr(tmp_path, UID, "Knight", "CUSTOM")
    (s / "knight.customskin").write_text(json.dumps({"value": _value("https://textures.minecraft.net/texture/k")}))
    assert skins.skin_texture_url(tmp_path, UID).endswith("/k")
    other = tmp_path / "other"
    url = "https://example.com/skin.png"
    s2 = _sr(other, UID, url, "URL", "CLASSIC")
    (s2 / f"{hashlib.sha256(url.encode()).hexdigest()}_CLASSIC.urlskin").write_text(
        json.dumps({"value": _value("https://textures.minecraft.net/texture/u")}))
    assert skins.skin_texture_url(other, UID).endswith("/u")


def test_untrusted_textures_and_missing_data_are_ignored(tmp_path):
    assert skins.skin_texture_url(tmp_path, UID) is None  # no SkinsRestorer
    s = _sr(tmp_path, UID, "evil", "CUSTOM")
    (s / "evil.customskin").write_text(json.dumps({"value": _value("http://169.254.169.254/latest")}))
    assert skins.skin_texture_url(tmp_path, UID) is None
    other = tmp_path / "x"
    _sr(other, UID, "../../etc/passwd", "CUSTOM")
    assert skins.skin_texture_url(other, UID) is None


def test_head_is_the_face_with_the_hat_layer():
    png = skins.render_head(_skin_png((200, 0, 0, 255)), 40)
    head = Image.open(io.BytesIO(png)).convert("RGBA")
    assert head.size == (40, 40)
    assert head.getpixel((1, 1)) == (255, 255, 255, 255)  # hat
    assert head.getpixel((20, 20)) == (200, 0, 0, 255)  # face


def test_an_opaque_hat_layer_is_not_drawn():
    img = Image.open(io.BytesIO(_skin_png((200, 0, 0, 255)))).convert("RGBA")
    for x in range(40, 48):
        for y in range(8, 16):
            img.putpixel((x, y), (0, 0, 0, 255))  # old skins: the unused hat area filled with black
    buf = io.BytesIO()
    img.save(buf, "PNG")
    head = Image.open(io.BytesIO(skins.render_head(buf.getvalue(), 16))).convert("RGBA")
    assert head.getpixel((8, 8)) == (200, 0, 0, 255)
