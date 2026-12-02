import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import itemicons, playerstats


@pytest.fixture(autouse=True)
def _isolated_log_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(playerstats, "CACHE_DIR", tmp_path / "cache")
    playerstats.clear_cache()
    yield
    playerstats.clear_cache()


def _make_inst(srv_dir: Path, *, level: str = "world", known: dict | None = None):
    props_file = srv_dir / "server.properties"
    if not props_file.exists():
        srv_dir.mkdir(parents=True, exist_ok=True)
        props_file.write_text(f"level-name={level}\n", encoding="utf-8")
    return SimpleNamespace(
        dir=srv_dir,
        cfg=SimpleNamespace(mc_version="1.21.4"),
        props=lambda: {"level-name": level},
        players_store=SimpleNamespace(data={"known": known or {}}, save=lambda: None),
    )


def test_classify_all_environmental_death_causes():
    samples = [
        ("hit the ground too hard", "cause:fall"),
        ("hit the ground too hard while trying to escape Zombie", "cause:fall"),
        ("fell from a high place", "cause:fall"),
        ("fell off a ladder", "cause:fall"),
        ("fell off some vines", "cause:fall"),
        ("fell off some weeping vines", "cause:fall"),
        ("fell off some twisting vines", "cause:fall"),
        ("fell off scaffolding", "cause:fall"),
        ("fell while climbing", "cause:fall"),
        ("fell out of the water", "cause:fall"),
        ("death.fell.accident.water", "cause:fall"),
        ("fell too far and was finished by Zombie", "cause:fall"),
        ("was doomed to fall by Skeleton using [Bow]", "cause:fall"),
        ("experienced kinetic energy", "cause:fly_into_wall"),
        ("experienced kinetic energy whilst trying to escape Phantom", "cause:fly_into_wall"),
        ("tried to swim in lava", "cause:lava"),
        ("tried to swim in lava to escape Blaze", "cause:lava"),
        ("walked into lava", "cause:lava"),
        ("discovered the floor was lava", "cause:hot_floor"),
        ("walked into danger zone due to Magma Cube", "cause:hot_floor"),
        ("walked into the danger zone due to Zombie", "cause:hot_floor"),
        ("went up in flames", "cause:fire"),
        ("walked into fire whilst fighting Blaze", "cause:fire"),
        ("burned to death", "cause:fire"),
        ("burnt to death", "cause:fire"),
        ("was burnt to a crisp while fighting Zombie", "cause:fire"),
        ("drowned", "cause:drown"),
        ("drowned whilst trying to escape Drowned", "cause:drown"),
        ("suffocated in a wall", "cause:in_wall"),
        ("was squished too much", "cause:cramming"),
        ("was squashed too much", "cause:cramming"),
        ("was squashed by a falling anvil", "cause:anvil"),
        ("was squashed by a falling anvil whilst fighting Skeleton", "cause:anvil"),
        ("was squashed by a falling block", "cause:falling_block"),
        ("was skewered by a falling stalactite", "cause:stalactite"),
        ("was impaled on a stalagmite", "cause:stalagmite"),
        ("was pricked to death", "cause:cactus"),
        ("walked into a cactus whilst trying to escape Creeper", "cause:cactus"),
        ("was poked to death by a sweet berry bush", "cause:sweet_berry_bush"),
        ("froze to death", "cause:freeze"),
        ("was frozen to death while fighting Stray", "cause:freeze"),
        ("starved to death", "cause:starve"),
        ("fell out of the world", "cause:out_of_world"),
        ("didn't want to live in the same world as Alex", "cause:out_of_world"),
        ("was knocked into the void by Enderman", "cause:out_of_world"),
        ("left the confines of this world", "cause:outside_border"),
        ("left the confines of this world while fighting Steve", "cause:outside_border"),
        ("walked into the world border", "cause:outside_border"),
        ("was struck by lightning", "cause:lightning"),
        ("blew up", "cause:explosion"),
        ("was killed by [Intentional Game Design]", "cause:bad_respawn_point"),
        ("went off with a bang", "cause:fireworks"),
        ("went off with a bang due to a firework fired from [Crossbow] by Pillager", "cause:fireworks"),
        ("withered away", "cause:wither"),
        ("was killed by magic", "cause:magic"),
        ("was killed by even more magic", "cause:magic"),
        ("was roasted in dragon breath", "cause:dragon_breath"),
        ("was roasted in dragon's breath by Ender Dragon", "cause:dragon_breath"),
        ("died from dehydration", "cause:dryout"),
        ("died", "cause:generic"),
        ("has died", "cause:generic"),
        ("died because of Alex", "cause:generic"),
        ("was killed", "cause:generic"),
        ("was killed while fighting Steve", "cause:generic"),
    ]
    for rest, expected in samples:
        assert playerstats.classify_death(rest) == expected, rest


def test_classify_entity_kills_and_ignore_non_deaths():
    entity_samples = [
        "was slain by Zombie",
        "was slain by Alex using [Diamond Sword]",
        "was shot by Skeleton",
        "was shot by a skull from Wither",
        "was fireballed by Ghast",
        "was impaled by Drowned",
        "was smashed by Alex with [Mace]",
        "was speared by Steve using [Spear]",
        "was obliterated by a sonically-charged shriek",
        "was stung to death",
        "was stung to death by Bee",
        "was killed trying to hurt Guardian",
        "was killed by Witch using magic",
        "was pummeled by Snow Golem",
        "was blown up by Creeper",
        "was squashed by Iron Golem",
    ]
    for rest in entity_samples:
        assert playerstats.classify_death(rest) == "entity", rest

    totals: dict[str, int] = {}
    causes: dict[str, dict[str, int]] = {}
    uuids: dict[str, list] = {}
    ignored = [
        b"[12:00:00] [Server thread/INFO]: <Steve> Steve tried to swim in lava\n",
        b"[12:00:00] [Async Chat Thread - #0/INFO]: Steve drowned\n",
        b"[12:00:00] [Server thread/INFO]: * Steve died\n",
        b"[12:00:00] [Server thread/WARN]: Steve drowned\n",
        b"[12:00:00] [Server thread/ERROR]: Steve fell out of the world\n",
        b"[12:00:00] [Server thread/INFO]: Named entity Villager['Bob'/12, l='world', x=1, y=2, z=3] died: ...\n",
    ]
    for line in ignored:
        playerstats._parse_line(line, totals, causes, uuids)
    assert totals == {} and causes == {}

    formatted = [
        b"[12:00:00 INFO]: [Not Secure] System chat: \xc2\xa7cSteve\xc2\xa7r hit the ground too hard\n",
        b"[12Jan2026 12:00:00.123] [Server thread/INFO] [net.minecraft.server.MinecraftServer/]: Alex fell out of the world\n",
        b"[12:00:00] [Server thread/INFO]: Actually, message was too long to deliver fully. Sorry! Here's stripped version: Steve was squashed by a falling anvil\n",
    ]
    for line in formatted:
        playerstats._parse_line(line, totals, causes, uuids)
    assert totals == {"steve": 2, "alex": 1}
    assert causes == {
        "steve": {"cause:fall": 1, "cause:anvil": 1},
        "alex": {"cause:out_of_world": 1},
    }


def test_player_stats_merges_world_and_log_causes_without_double_counting(tmp_path):
    srv = tmp_path / "srv"
    uid = "00000000-0000-4000-8000-000000000001"
    stats_dir = srv / "world" / "stats"
    stats_dir.mkdir(parents=True)
    (stats_dir / f"{uid}.json").write_text(
        json.dumps({
            "DataVersion": 4082,
            "stats": {
                "minecraft:custom": {"minecraft:deaths": 3, "minecraft:play_time": 1200},
                "minecraft:killed_by": {"minecraft:zombie": 2},
            },
        }),
        encoding="utf-8",
    )
    logs = srv / "logs"
    logs.mkdir()
    (logs / "latest.log").write_text(
        "\n".join([
            f"[12:00:00] [Server thread/INFO]: UUID of player OldNick is {uid}",
            "[12:01:00] [Server thread/INFO]: OldNick hit the ground too hard",
            f"[12:02:00] [Server thread/INFO]: UUID of player Steve is {uid}",
            "[12:03:00] [Server thread/INFO]: Steve was slain by Zombie",
            "[12:04:00] [Server thread/INFO]: Steve tried to swim in lava",
        ]) + "\n",
        encoding="utf-8",
    )

    inst = _make_inst(srv, known={"steve": {"name": "Steve", "uuid": uid, "last_seen": 100}})
    assert playerstats.death_counts(inst, inst.players_store.data["known"], ["Steve"]) == {"steve": 3}

    st = playerstats.player_stats(inst, uid)
    assert st is not None
    assert st["name"] == "Steve"
    assert st["deaths"] == 3
    assert st["top"]["killed_by"] == [
        {"id": "minecraft:zombie", "count": 2},
        {"id": "cause:fall", "count": 1},
        {"id": "cause:lava", "count": 1},
    ]

    # Works from log history alone when no <uuid>.json exists yet.
    uid2 = "00000000-0000-4000-8000-000000000002"
    logs.joinpath("latest.log").write_text(
        f"[12:05:00] [Server thread/INFO]: UUID of player Alex is {uid2}\n"
        "[12:06:00] [Server thread/INFO]: Alex was squashed by a falling anvil\n",
        encoding="utf-8",
    )
    st2 = playerstats.player_stats(inst, uid2)
    assert st2 is not None
    assert st2["name"] == "Alex"
    assert st2["deaths"] == 1
    assert st2["top"]["killed_by"] == [{"id": "cause:anvil", "count": 1}]


def test_persistent_log_cache_avoids_reparsing_after_restart(tmp_path, monkeypatch):
    srv = tmp_path / "srv"
    logs = srv / "logs"
    logs.mkdir(parents=True)
    uid = "00000000-0000-4000-8000-000000000003"
    stats_dir = srv / "world" / "stats"
    stats_dir.mkdir(parents=True)
    (stats_dir / f"{uid}.json").write_text(
        json.dumps({"DataVersion": 4082, "stats": {"minecraft:custom": {"minecraft:deaths": 3}}}),
        encoding="utf-8",
    )

    with gzip.open(logs / "2026-11-19-1.log.gz", "wb") as gz:
        gz.write(
            f"[10:00:00] [Server thread/INFO]: UUID of player Steve is {uid}\n"
            "[10:01:00] [Server thread/INFO]: Steve hit the ground too hard\n".encode("utf-8")
        )
    (logs / "2026-11-19-2.log").write_text(
        "[11:00:00] [Server thread/INFO]: Steve tried to swim in lava\n",
        encoding="utf-8",
    )
    (logs / "latest.log").write_text(
        "[12:00:00] [Server thread/INFO]: Steve was squashed by a falling anvil\n",
        encoding="utf-8",
    )

    inst = _make_inst(srv, known={"steve": {"name": "Steve", "uuid": uid}})
    assert playerstats.death_counts(inst, inst.players_store.data["known"], []) == {"steve": 3}
    cache_files = list((playerstats.CACHE_DIR / "logdeaths").glob("*.json"))
    assert len(cache_files) == 1

    # Simulate panel restart: drop RAM cache and verify zero log lines or .gz files are re-read.
    playerstats.clear_cache()
    with monkeypatch.context() as mp:
        mp.setattr(gzip, "open", lambda *_a, **_kw: pytest.fail("rotated .gz log should not be re-opened"))
        mp.setattr(playerstats, "_parse_line", lambda *_a, **_kw: pytest.fail("cached logs should not be re-parsed"))
        assert playerstats.death_counts(inst, inst.players_store.data["known"], []) == {"steve": 3}
        assert playerstats._log_names(inst, {uid}) == {uid: "Steve"}
        st = playerstats.player_stats(inst, uid)
        assert st is not None and st["top"]["killed_by"] == [
            {"id": "cause:anvil", "count": 1},
            {"id": "cause:fall", "count": 1},
            {"id": "cause:lava", "count": 1},
        ]

    # Appending to latest.log after restart must parse ONLY the new complete lines from saved offset.
    parsed_lines: list[bytes] = []
    orig_parse_line = playerstats._parse_line

    def spy_parse_line(raw: bytes, totals, causes, uuids):
        parsed_lines.append(raw)
        return orig_parse_line(raw, totals, causes, uuids)

    with (logs / "latest.log").open("ab") as fh:
        fh.write(b"[12:05:00] [Server thread/INFO]: Steve drowned\n")
        fh.write(b"[12:06:00] [Server thread/INFO]: Steve froze to death")  # partial line without newline
    playerstats.clear_cache()
    with monkeypatch.context() as mp:
        mp.setattr(gzip, "open", lambda *_a, **_kw: pytest.fail("rotated .gz log should stay cached"))
        mp.setattr(playerstats, "_parse_line", spy_parse_line)
        assert playerstats.death_counts(inst, inst.players_store.data["known"], []) == {"steve": 4}
    assert parsed_lines == [b"[12:05:00] [Server thread/INFO]: Steve drowned\n"]

    # Completing the partial line reads only that line.
    parsed_lines.clear()
    with (logs / "latest.log").open("ab") as fh:
        fh.write(b"\n")
    with monkeypatch.context() as mp:
        mp.setattr(playerstats, "_parse_line", spy_parse_line)
        assert playerstats.death_counts(inst, inst.players_store.data["known"], []) == {"steve": 5}
    assert len(parsed_lines) == 1

    # Replacing latest.log with a larger new-session file is detected via head_sha1 and reparsed cleanly.
    (logs / "latest.log").write_text(
        "[00:00:00] [Server thread/INFO]: Starting minecraft server version 1.21.4\n"
        + "\n".join(["[00:00:01] [Server thread/INFO]: Loading spawn chunks"] * 20)
        + "\n[00:01:00] [Server thread/INFO]: Steve experienced kinetic energy\n",
        encoding="utf-8",
    )
    playerstats.clear_cache()
    st_replaced = playerstats.player_stats(inst, uid)
    assert st_replaced is not None
    assert dict((i["id"], i["count"]) for i in st_replaced["top"]["killed_by"]) == {
        "cause:fall": 1,
        "cause:fly_into_wall": 1,
        "cause:lava": 1,
    }

    # Deleting a rotated log prunes its cached counts from both RAM and JSON cache.
    (logs / "2026-11-19-1.log.gz").unlink()
    st_pruned = playerstats.player_stats(inst, uid)
    assert st_pruned is not None
    assert dict((i["id"], i["count"]) for i in st_pruned["top"]["killed_by"]) == {
        "cause:fly_into_wall": 1,
        "cause:lava": 1,
    }
    persisted = json.loads(cache_files[0].read_text(encoding="utf-8"))
    assert "2026-11-19-1.log.gz" not in persisted["files"]

    # forget() removes cached disk state cleanly.
    playerstats.forget(srv)
    assert not cache_files[0].exists()


def test_itemicons_special_fallbacks(tmp_path):
    blocks = {
        "minecraft:magma_block": 0,
        "minecraft:campfire": 1,
        "minecraft:gravel": 2,
        "minecraft:piston": 3,
        "minecraft:anvil": 4,
        "minecraft:sand": 5,
        "minecraft:pointed_dripstone": 6,
        "minecraft:cactus": 7,
        "minecraft:bedrock": 8,
        "minecraft:barrier": 9,
        "minecraft:lightning_rod": 10,
        "minecraft:tnt": 11,
        "minecraft:respawn_anchor": 12,
        "minecraft:wither_rose": 13,
        "minecraft:brewing_stand": 14,
        "minecraft:sponge": 15,
    }
    flat = {
        "minecraft:feather": 16,
        "minecraft:elytra": 17,
        "minecraft:lava_bucket": 18,
        "minecraft:water_bucket": 19,
        "minecraft:sweet_berries": 20,
        "minecraft:powder_snow_bucket": 21,
        "minecraft:rotten_flesh": 22,
        "minecraft:firework_rocket": 23,
        "minecraft:dragon_breath": 24,
        "minecraft:bone": 25,
        "minecraft:diamond_sword": 26,
    }
    pack = itemicons.IconPack("test", tmp_path / "test.mnpk", has_vanilla=True, blobs=[], blocks=blocks, flat=flat)
    for key in itemicons._SPECIAL_ICON_FALLBACKS:
        assert pack.resolve_blob(key) is not None, key
    assert pack.resolve_blob("cause:fall") == 16
    assert pack.resolve_blob("cause:anvil") == 4
    assert pack.resolve_blob("cause:lava") == 18
    assert pack.resolve_blob("minecraft:player") == 26
    assert pack.resolve_blob("cause:does_not_exist") is None
