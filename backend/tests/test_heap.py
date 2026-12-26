from types import SimpleNamespace

import pytest

from app import manager as manager_mod
from app.heap import HeapLog, parse
from app.models import JavaConfig, LaunchSpec, PanelSettings, ServerConfig

MB = 1024 * 1024


@pytest.mark.parametrize("line,used", [
    ("[5.577s] GC(5) Pause Young (Normal) (G1 Evacuation Pause) 3295M->412M(10240M) 9.407ms", 412 * MB),
    ("[9.120s] GC(9) Pause Full (System.gc()) 512M->98M(512M) 20.1ms", 98 * MB),
    ("[6.700s] GC(14) Major Collection (Proactive) 172M(34%)->104M(20%) 0.002s", 104 * MB),  # generational ZGC
    ("[6.700s] GC(2) Garbage Collection (Warmup) 1024M(10%)->310M(3%)", 310 * MB),  # ZGC before Java 21
    ("2.345: [GC pause (G1 Evacuation Pause) (young) 1024.0M->24.5M(2048.0M), 0.0091 secs]", int(24.5 * MB)),  # Java 8
    ("0.123: [GC (Allocation Failure)  33280K->5104K(125952K), 0.0035 secs]", 5104 * 1024),
])
def test_heap_after_collection_is_read_from_every_log_format(line, used):
    assert parse(line) == used


def test_last_collection_wins_and_other_lines_are_ignored():
    text = "\n".join([
        "[0.007s] Using G1",
        "[1.000s] GC(0) Pause Young (Normal) (G1 Evacuation Pause) 100M->50M(512M) 1ms",
        "[2.000s] GC(1) Pause Young (Concurrent Start) (Metadata GC Threshold) 200M->60M(512M) 1ms",
        "[2.100s] GC(2) Pause Remark 190M->190M(512M) 1ms",  # still counts garbage made since the last collection
        "[2.200s] GC(2) Pause Cleanup 195M->195M(512M) 1ms",
        "[2.300s] GC(2) Concurrent Mark Cycle 200ms",
    ])
    assert parse(text) == 60 * MB
    assert parse("[0.007s] Using G1\n") is None


def test_log_is_created_before_the_flag_is_used(tmp_path):
    heap = HeapLog(tmp_path / "gc" / "s1.log")
    assert heap.read() is None  # not measured: the panel falls back to the process memory
    assert heap.prepare(21) == [f"-Xlog:gc:file={heap.path}:uptime:filecount=1,filesize=1m"]
    assert heap.path.is_file()  # the JVM would not start if it could not open the log
    assert heap.read() == 0
    heap.path.write_text("[1.0s] GC(0) Pause Young (Normal) (G1 Evacuation Pause) 100M->50M(512M) 1ms\n")
    assert heap.read() == 50 * MB
    heap.path.write_text("")  # just rotated
    assert heap.read() == 50 * MB
    heap.prepare(21)  # a restart starts from zero
    assert heap.read() == 0
    heap.remove()
    assert heap.read() is None and not heap.path.exists()


def test_no_flag_when_the_log_cannot_be_used(tmp_path):
    (tmp_path / "blocked").write_text("a file where the folder should be")
    assert HeapLog(tmp_path / "blocked" / "s1.log").prepare(21) == []
    heap = HeapLog(tmp_path / "s1.log")
    assert heap.prepare(None) == []
    assert heap.prepare(8, "-Xloggc:logs/gc.log") == []  # Java 8 has one GC log – the owner's
    assert heap.prepare(8) == [f"-Xloggc:{heap.path}"]


def _instance(tmp_path, monkeypatch):
    monkeypatch.setattr(manager_mod, "SERVERS_DIR", tmp_path / "servers")
    monkeypatch.setattr(manager_mod, "PANEL_DIR", tmp_path / "panel")
    monkeypatch.setattr(manager_mod, "TMP_DIR", tmp_path / "tmp")
    cfg = ServerConfig(id="s1", name="Survival", type="paper", mc_version="1.21.4", subdomain="s1", internal_port=25600,
                       installed=True, launch=LaunchSpec(kind="jar", target="paper.jar"), java=JavaConfig(max_ram_mb=10240))
    return manager_mod.ServerInstance(SimpleNamespace(settings=PanelSettings()), cfg)


class FakeProcess:
    def __init__(self, name, rss, children=()):
        self._name, self._rss, self._children = name, rss, list(children)

    def oneshot(self):
        import contextlib
        return contextlib.nullcontext()

    def name(self):
        return self._name

    def cpu_percent(self, _interval):
        return 5.0

    def memory_info(self):
        return SimpleNamespace(rss=self._rss)

    def children(self, recursive):
        return self._children


def test_summary_reports_used_heap_next_to_the_full_process(tmp_path, monkeypatch):
    inst = _instance(tmp_path, monkeypatch)
    assert inst.summary()["heap"] is None  # stopped
    flags = inst._heap_log.prepare(21)
    cmd = inst.build_command("java", 21, flags)
    assert cmd.index(flags[0]) < cmd.index("-jar")
    assert flags[0] not in inst.build_command("java", 21)

    inst.proc = SimpleNamespace(returncode=None)
    inst._ps = FakeProcess("java", 10800 * MB)  # AlwaysPreTouch: full right after the start
    inst._heap_log.path.write_text("[9.0s] GC(3) Pause Young (Normal) (G1 Evacuation Pause) 3584M->640M(10240M) 9ms\n")
    inst.sample()
    summary = inst.summary()
    assert summary["mem"] == 10800 * MB and summary["heap"] == 640 * MB


def test_launcher_with_a_second_jvm_falls_back_to_process_memory(tmp_path, monkeypatch):
    inst = _instance(tmp_path, monkeypatch)
    inst._heap_log.prepare(21)
    inst.proc = SimpleNamespace(returncode=None)
    inst._ps = FakeProcess("java", 100 * MB, [FakeProcess("java", 3000 * MB)])
    inst.sample()
    assert inst.stats[-1]["heap"] is None and inst.stats[-1]["mem"] == 3100 * MB
