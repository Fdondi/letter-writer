from .base import BaseClient, ModelRole, merge_system_cache_prefix_into_system
from openai import OpenAI
from typing import List, Dict, Any, Optional
import logging
import os
import shutil
import json
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
import typer
from langsmith import traceable

from letter_writer.local_pricing import (
    compute_local_inference_cost_usd,
    is_local_energy_pricing_configured,
)

logger = logging.getLogger(__name__)


def _running_in_container() -> bool:
    """Docker creates /.dockerenv; Podman creates /run/.containerenv instead."""
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def _default_local_base_url() -> str:
    """LM Studio on the host: containers must use host.docker.internal, not localhost."""
    if _running_in_container():
        return "http://host.docker.internal:1234/v1"
    return "http://localhost:1234/v1"


class LocalGpuBusyError(RuntimeError):
    """The local GPU is busy with another workload (e.g. Salad), which has priority."""


_LOAD_LOCK = threading.Lock()


def gpu_busy(busy_pct: float = 30, max_used_mib: Optional[float] = None) -> Optional[str]:
    """Why the local GPU is busy, or None when it is idle or cannot be checked (no nvidia-smi,
    e.g. inside the backend container). Salad's WSL workload is not listed among nvidia-smi's
    processes, so utilization is the signal: LM Studio idling with a model loaded is ~0%.
    ``max_used_mib`` (before loading a model): Salad also holds its VRAM while idle between
    jobs, so any memory beyond the desktop's share counts as taken."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return None
    try:
        out = subprocess.run(
            [smi, "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
        ).stdout
        # shortcut: one sample; a short spike can skip a free GPU. Sample several if that happens often.
        for line in out.strip().splitlines():
            util, used, total = (float(x) for x in line.split(","))
            if util >= busy_pct:
                return f"local GPU is {util:.0f}% busy ({used:.0f}/{total:.0f} MiB) with another workload (Salad has priority)"
            if max_used_mib is not None and used > max_used_mib:
                return f"local GPU memory is taken ({used:.0f}/{total:.0f} MiB) by another workload (Salad has priority); not loading a model"
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return None


def _lms_binary() -> Optional[str]:
    """LM Studio's ``lms`` CLI: on PATH, or where LM Studio installs it."""
    found = shutil.which("lms")
    if found:
        return found
    for name in ("lms.exe", "lms"):
        path = Path.home() / ".cache" / "lm-studio" / "bin" / name
        if path.exists():
            return str(path)
    return None


class LocalClient(BaseClient):
    """Client for LM Studio (or any OpenAI-compatible local server).

    Base URL: ``LOCAL_LLM_BASE_URL`` if set, else ``http://localhost:1234/v1`` on the
    host, or ``http://host.docker.internal:1234/v1`` when running inside a container
    so the host's LM Studio is reachable. API key defaults to ``lm-studio`` or
    ``LOCAL_LLM_API_KEY``. Model roles are ignored — whatever model is loaded locally is used.
    """

    def __init__(self):
        super().__init__()
        self._base_url = os.getenv("LOCAL_LLM_BASE_URL") or _default_local_base_url()
        api_key = os.getenv("LOCAL_LLM_API_KEY") or "lm-studio"
        # Match reverse-proxy long timeouts: local inference often runs many minutes.
        _timeout_s = float(os.getenv("LOCAL_LLM_HTTP_TIMEOUT_SECONDS", "1800"))
        self.client = OpenAI(
            base_url=self._base_url,
            api_key=api_key,
            timeout=_timeout_s,
        )

    def _record_local_usage_and_cost(
        self,
        input_tokens: int,
        output_tokens: int,
        energy_cost_usd: float,
    ) -> None:
        """Accumulate token counts for stats; dollar cost is energy-based only (not per-token)."""
        self.total_input_tokens += input_tokens
        self.total_output_tokens += output_tokens
        self.total_cost += energy_cost_usd

    def loaded_model(self) -> Optional[str]:
        """Id of the chat model LM Studio has loaded (its REST API), or None (none, or unreachable)."""
        root = self._base_url.rstrip("/").removesuffix("/v1")
        try:
            with urllib.request.urlopen(f"{root}/api/v0/models", timeout=5) as resp:
                data = json.load(resp)
        except (OSError, ValueError):
            return None
        for m in data.get("data") or []:
            if m.get("state") == "loaded" and m.get("type") in ("llm", "vlm"):
                return m.get("id")
        return None

    def _load_cfg(self) -> Dict[str, Any]:
        return self.config.get("load") or {}

    def _ensure_model(self, picked: Optional[str]) -> str:
        """The model to call. A loaded model is used as is (a model picked in the UI must be
        that one). Else ``picked``, or ``load.try_models`` of local.json in order, is loaded with
        ``lms`` — only onto an idle GPU with free VRAM, with an idle TTL so the GPU goes back to
        Salad. Without ``lms`` (the backend container) nothing is loaded and the server answers."""
        if picked == "local-model":
            picked = None  # the picker's "whatever is loaded" entry
        cfg = self._load_cfg()
        with _LOAD_LOCK:
            loaded = self.loaded_model()
            if loaded:
                if picked and picked != loaded:
                    raise RuntimeError(f"LM Studio has {loaded} loaded, not the picked {picked}; unload it or pick {loaded}")
                return loaded
            lms = _lms_binary()
            if not lms:
                return picked or "local-model"
            busy = gpu_busy(float(cfg.get("gpu_busy_pct", 30)), max_used_mib=float(cfg.get("gpu_max_used_mib", 3072)))
            if busy:
                raise LocalGpuBusyError(busy)
            ttl = str(int(cfg.get("idle_ttl_s", 900)))
            errors = []
            for model in [picked] if picked else list(cfg.get("try_models") or []):
                typer.echo(f"[INFO] loading local model {model} (idle TTL {ttl}s)")
                proc = subprocess.run(
                    [lms, "load", model, "--yes", "--ttl", ttl],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                )
                if proc.returncode == 0:
                    return self.loaded_model() or model
                errors.append(f"{model}: {(proc.stderr or proc.stdout).strip()[-300:]}")
            raise RuntimeError("no local model could be loaded: " + ("; ".join(errors) or "load.try_models in local.json is empty"))

    def _format_messages(self, system: str, user_messages: List[str]) -> List[Dict]:
        return [{"role": "system", "content": system}] + [
            {"role": "user", "content": message} for message in user_messages
        ]

    @traceable(run_type="llm", name="Local.call")
    def call(
        self,
        model_role: ModelRole | str,
        system: str,
        user_messages: List[str],
        search: bool = False,
        response_format: Optional[Dict[str, Any]] = None,
        cache_prefix: Optional[str] = None,
        system_cache_prefix: Optional[str] = None,
        prompt_cache_key: Optional[str] = None,
    ) -> str:
        _ = cache_prefix, prompt_cache_key
        system_prompt = merge_system_cache_prefix_into_system(system, system_cache_prefix)
        messages = self._format_messages(system_prompt, user_messages)
        model = "local-model"  # until _ensure_model() names the model to call (below)
        def _return_with_audit(text: str) -> str:
            self._record_llm_io(
                model=model,
                system=system_prompt,
                user_messages=user_messages,
                search=search,
                response_format=response_format,
                output_text=text,
            )
            return text
        try:
            busy = gpu_busy(float(self._load_cfg().get("gpu_busy_pct", 30)))
            if busy:
                raise LocalGpuBusyError(busy)
            # The user's per-role pick (settings) arrives as a model id string, like for other vendors.
            model_role = self.resolve_effective_model_role(model_role)
            model = self._ensure_model(model_role.split("@")[0].strip() if isinstance(model_role, str) else None)
        except Exception as e:
            self._record_llm_io(model=model, system=system_prompt, user_messages=user_messages, search=search, response_format=response_format, error=str(e))
            raise
        if search:
            typer.echo("[WARNING] search not supported for local models, ignoring")
        typer.echo(f"[INFO] using local model (LM Studio) at {self._base_url}")
        request_kwargs: Dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        if response_format:
            request_kwargs["response_format"] = response_format
        t0 = time.perf_counter()
        try:
            response = self.client.chat.completions.create(**request_kwargs)
        except Exception as e:
            self._record_llm_io(
                model=model,
                system=system_prompt,
                user_messages=user_messages,
                search=search,
                response_format=response_format,
                error=str(e),
            )
            raise
        elapsed = time.perf_counter() - t0

        energy_cost = compute_local_inference_cost_usd(elapsed)
        in_t = out_t = 0
        if response.usage:
            in_t = response.usage.prompt_tokens or 0
            out_t = response.usage.completion_tokens or 0
        self._record_local_usage_and_cost(in_t, out_t, energy_cost)

        if not is_local_energy_pricing_configured():
            logger.debug(
                "Local inference cost $0.00 (elapsed=%.2fs); set LOCAL_GPU_WATTS_AT_100 and "
                "LOCAL_ENERGY_PRICE_PER_KWH for energy-based pricing.",
                elapsed,
            )
        else:
            logger.debug(
                "Local inference energy cost $%.6f (elapsed=%.2fs)",
                energy_cost,
                elapsed,
            )

        return _return_with_audit(response.choices[0].message.content.strip())
