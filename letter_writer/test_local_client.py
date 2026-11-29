"""LocalClient gives the GPU up when another workload (Salad) is using it, and loads its model
(local.json ``load.try_models``, in order) only onto an idle GPU with free VRAM."""
from types import SimpleNamespace

import pytest

from letter_writer.clients import local
from letter_writer.clients.base import ModelRole
from letter_writer.clients.local import LocalClient, LocalGpuBusyError, gpu_busy


class Host:
    """Fake nvidia-smi and lms: ``smi`` is the GPU line, ``loads`` the lms results per model."""

    def __init__(self, monkeypatch, smi, loads=None):
        self.smi, self.loads, self.loaded = smi, loads or {}, []
        monkeypatch.setattr(local.shutil, "which", lambda name: name if name in ("nvidia-smi", "lms") else None)
        monkeypatch.setattr(local.subprocess, "run", self.run)

    def run(self, argv, **_):
        if argv[0] == "nvidia-smi":
            return SimpleNamespace(stdout=self.smi + "\n")
        assert argv[:2] == ["lms", "load"] and argv[3:] == ["--yes", "--ttl", "900"]
        self.loaded.append(argv[2])
        ok = self.loads.get(argv[2], False)
        return SimpleNamespace(returncode=0 if ok else 1, stdout="", stderr="" if ok else "out of memory")


def _client(monkeypatch, loaded=None):
    client = LocalClient()
    client.client = None  # a chat request would fail with AttributeError
    monkeypatch.setattr(client, "loaded_model", lambda: loaded)
    return client


def test_busy_gpu_raises_before_any_request(monkeypatch):
    Host(monkeypatch, "99, 24248, 24576")
    with pytest.raises(LocalGpuBusyError, match="99% busy"):
        _client(monkeypatch).call(ModelRole.LETTER_DRAFT, "s", ["u"])


def test_vram_held_by_idle_salad_blocks_loading(monkeypatch):
    host = Host(monkeypatch, "0, 24248, 24576", loads={"gemma-4-26b-a4b-it": True})
    with pytest.raises(LocalGpuBusyError, match="memory is taken"):
        _client(monkeypatch).call(ModelRole.LETTER_DRAFT, "s", ["u"])
    assert host.loaded == []


def test_free_gpu_loads_the_first_model_that_loads(monkeypatch):
    host = Host(monkeypatch, "0, 900, 24576", loads={"google/gemma-4-e4b": True})
    assert _client(monkeypatch)._ensure_model(None) == "google/gemma-4-e4b"
    assert host.loaded == ["gemma-4-26b-a4b-it", "google/gemma-4-e4b"]


def test_a_picked_model_is_the_only_one_tried_and_a_loaded_model_is_reused(monkeypatch):
    host = Host(monkeypatch, "0, 900, 24576", loads={"google/gemma-4-e4b": True})
    assert _client(monkeypatch)._ensure_model("google/gemma-4-e4b") == "google/gemma-4-e4b"
    assert host.loaded == ["google/gemma-4-e4b"]
    assert _client(monkeypatch, loaded="gemma-4-26b-a4b-it")._ensure_model(None) == "gemma-4-26b-a4b-it"
    with pytest.raises(RuntimeError, match="not the picked"):
        _client(monkeypatch, loaded="gemma-4-26b-a4b-it")._ensure_model("google/gemma-4-e4b")


def test_idle_gpu_and_missing_nvidia_smi_are_not_busy(monkeypatch):
    Host(monkeypatch, "2, 20000, 24576")  # LM Studio idling with a model loaded
    assert gpu_busy() is None
    monkeypatch.setattr(local.shutil, "which", lambda name: None)
    assert gpu_busy() is None
