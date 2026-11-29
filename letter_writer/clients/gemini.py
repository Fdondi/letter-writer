from __future__ import annotations

from typing import Any, List, Tuple, cast, Dict, Optional

import typer
from langsmith import traceable

from functools import partial

from . import batch_api
from .base import BaseClient, ModelRole, merge_system_cache_prefix_into_system
from .llm_errors import reraise_if_insufficient_credits
from .model_override import apply_model_override_thinking

genai: Any = None
types: Any = None
try:
    from google import genai as _genai_mod
    from google.genai import types as _types_mod

    genai = _genai_mod
    types = _types_mod
except Exception:  # pragma: no cover
    pass


# Not in the documented JSON Schema subset:
# https://ai.google.dev/gemini-api/docs/generate-content/structured-output
_GEMINI_UNSUPPORTED_SCHEMA_KEYS = {"minLength", "maxLength"}

# UI/config level -> API ``thinking_level``. Gemini models accept Low/Medium/High;
# Gemma 4 only accepts Minimal (off) / High. Each model lists its levels in gemini.json.
_THINKING_LEVELS = {"Minimal": "MINIMAL", "Low": "LOW", "Medium": "MEDIUM", "High": "HIGH"}


def _strip_unsupported_schema_keys(schema: Any) -> Any:
    """Recursively remove JSON Schema keys outside Gemini's documented subset."""
    if isinstance(schema, dict):
        return {
            k: _strip_unsupported_schema_keys(v)
            for k, v in schema.items()
            if k not in _GEMINI_UNSUPPORTED_SCHEMA_KEYS
        }
    if isinstance(schema, list):
        return [_strip_unsupported_schema_keys(item) for item in schema]
    return schema


class GeminiClient(BaseClient):
    def __init__(self):
        super().__init__()
        if genai is None:
            raise ImportError(
                "Gemini client requires the 'google-genai' package. Install it to use Gemini models."
            )
        # v1beta: on the SDK's default (v1) gemini-2.5-flash-lite rejects any system instruction
        # ("Developer instruction is not enabled for api version v1"); newer models take both.
        self.client = genai.Client(http_options=types.HttpOptions(api_version="v1beta"))

    def _get_gemini_pricing(self, model_name: str) -> dict:
        """
        Gemini pricing is data-driven and supports either:
        - fixed number: "input": 0.30
        - tier dict: "input": {"low": 1.25, "high": 2.50, "threshold": 200000}
        Threshold is optional and falls back to defaults.threshold.
        """
        cfg: Any = self._load_cost_config()
        if not isinstance(cfg, dict):
            return {
                "threshold_in": 0,
                "threshold_out": 0,
                "low_input": 0.0,
                "high_input": 0.0,
                "low_output": 0.0,
                "high_output": 0.0,
                "search": 0.0,
                "cached_mult": 1.0,
            }

        defaults = cfg.get("defaults", {})
        default_search = float((defaults.get("search", 0.0) if isinstance(defaults, dict) else 0.0) or 0.0)
        default_threshold = int((defaults.get("threshold", 0) if isinstance(defaults, dict) else 0) or 0)
        default_cached_mult = float((defaults.get("input_cached_mult", 1.0) if isinstance(defaults, dict) else 1.0) or 1.0)

        models = cfg.get("models", {})
        model_cfg = models.get(model_name, {}) if isinstance(models, dict) else {}
        if not isinstance(model_cfg, dict):
            model_cfg = {}

        def _parse_price_field(field, *, default_thr: int) -> Tuple[float, float, int]:
            if isinstance(field, (int, float)):
                v = float(field)
                return v, v, int(default_thr or 0)
            if isinstance(field, dict):
                low = float(field.get("low", 0.0) or 0.0)
                high = float(field.get("high", low) or 0.0)
                thr = int(field.get("threshold", default_thr) or 0)
                return low, high, thr
            return 0.0, 0.0, int(default_thr or 0)

        input_low, input_high, threshold_in = _parse_price_field(
            model_cfg.get("input", 0.0), default_thr=default_threshold
        )
        output_low, output_high, threshold_out = _parse_price_field(
            model_cfg.get("output", 0.0), default_thr=default_threshold
        )

        return {
            "threshold_in": threshold_in,
            "threshold_out": threshold_out,
            "low_input": input_low,
            "high_input": input_high,
            "low_output": output_low,
            "high_output": output_high,
            "search": float(model_cfg.get("search", default_search) or 0.0),
            "cached_mult": float(model_cfg.get("input_cached_mult", default_cached_mult) or 1.0),
        }

    def track_cost(
        self,
        model_name: str,
        input_tokens: int,
        output_tokens: int,
        search_queries: int = 0,
        cached_tokens: int = 0,
    ):
        p = self._get_gemini_pricing(model_name)

        # Input/output measured against threshold independently.
        input_price = p["high_input"] if input_tokens > p["threshold_in"] else p["low_input"]
        output_price = p["high_output"] if output_tokens > p["threshold_out"] else p["low_output"]

        # Implicit context-cache hits are billed at input_cached_mult of the input rate.
        uncached = max(0, input_tokens - cached_tokens)
        input_cost = (uncached / 1_000_000) * input_price + (
            (cached_tokens / 1_000_000) * input_price * p["cached_mult"]
        )
        output_cost = (output_tokens / 1_000_000) * output_price
        search_cost = (search_queries / 1_000) * p["search"]

        self.total_cost += input_cost + output_cost + search_cost
        self.total_input_tokens += input_tokens
        self.total_output_tokens += output_tokens
        self.total_cached_tokens += cached_tokens
        self.total_search_queries += search_queries
        
        typer.echo(f"[DEBUG] track_cost called: in={input_tokens}, out={output_tokens}, totals: in={self.total_input_tokens}, out={self.total_output_tokens}")

    @traceable(run_type="llm", name="Gemini.call")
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
        _ = prompt_cache_key
        _ = cache_prefix  # user-message cache block is Anthropic-only today
        system_prompt = merge_system_cache_prefix_into_system(system, system_cache_prefix)
        if types is None:
            raise ImportError(
                "Gemini client requires the 'google-genai' package. Install it to use Gemini models."
            )

        if search:
            grounding_tool = types.Tool(google_search=types.GoogleSearch())
            tools = [grounding_tool]
        else:
            tools = []

        model_role = self.resolve_effective_model_role(model_role)
        if isinstance(model_role, str):
            model_name, thinking_cfg = apply_model_override_thinking("gemini", model_role)
        else:
            model_name = self.get_model_for_role(model_role)
            thinking_cfg = self.get_thinking_config(model_role)
        def _return_with_audit(text: str) -> str:
            self._record_llm_io(
                model=model_name,
                system=system_prompt,
                user_messages=user_messages,
                search=search,
                response_format=response_format,
                output_text=text,
            )
            return text
        thinking_level = thinking_cfg.get("thinking_level")  # None | "Minimal" | "Low" | "Medium" | "High"
        typer.echo(
            f"[INFO] using Gemini model {model_name}"
            + (f" thinking={thinking_level}" if thinking_level else "")
            + (" with search" if search else "")
        )

        # Validate and filter user_messages - Gemini API requires all strings to be non-None
        validated_messages = []
        for i, msg in enumerate(user_messages):
            if msg is None:
                typer.echo(f"[WARNING] Skipping None message at index {i}")
                continue
            if not isinstance(msg, str):
                typer.echo(f"[WARNING] Converting non-string message at index {i} to string")
                msg = str(msg)
            if msg.strip():  # Only add non-empty messages
                validated_messages.append(msg)
        
        if not validated_messages:
            raise ValueError("No valid user messages provided to Gemini API (all were None or empty)")

        try:
            schema = ((response_format or {}).get("json_schema") or {}).get("schema")
            cfg: Dict[str, Any] = {
                "system_instruction": system_prompt,
                "tools": cast(Any, tools),
            }
            if thinking_level in _THINKING_LEVELS:
                cfg["thinking_config"] = types.ThinkingConfig(
                    thinking_level=_THINKING_LEVELS[thinking_level]
                )
            if schema:
                # response_schema (OpenAPI subset) rejects additionalProperties client-side
                # on the Developer API; response_json_schema passes JSON Schema through.
                cfg["response_mime_type"] = "application/json"
                cfg["response_json_schema"] = _strip_unsupported_schema_keys(schema)
            send = (
                partial(batch_api.gemini_generate, self.client)
                if batch_api.batch_request()
                else self.client.models.generate_content
            )
            response = send(
                model=model_name,
                config=types.GenerateContentConfig(**cfg),
                contents=validated_messages,
            )
        except Exception as exc:
            self._record_llm_io(
                model=model_name,
                system=system_prompt,
                user_messages=user_messages,
                search=search,
                response_format=response_format,
                error=str(exc),
            )
            reraise_if_insufficient_credits(exc, vendor="gemini")
            raise RuntimeError(f"Gemini generate_content failed: {exc}") from exc

        # Track cost from usage metadata
        usage = getattr(response, "usage_metadata", None)
        
        # Debug: log what we're getting from the response
        typer.echo(f"[DEBUG] Gemini response usage_metadata: {usage}")
        if usage is not None:
            typer.echo(f"[DEBUG] prompt_token_count: {getattr(usage, 'prompt_token_count', 'MISSING')}")
            typer.echo(f"[DEBUG] candidates_token_count: {getattr(usage, 'candidates_token_count', 'MISSING')}")
        
        if usage is not None:
            prompt_tokens = getattr(usage, "prompt_token_count", None)
            # candidates_token_count covers only the visible response; thinking tokens
            # are reported separately in thoughts_token_count and billed at the same
            # output rate, so we add them together for accurate cost tracking.
            thinking_tokens = int(getattr(usage, "thoughts_token_count", 0) or 0)
            output_tokens = (getattr(usage, "candidates_token_count", None) or 0) + thinking_tokens
            if thinking_tokens:
                typer.echo(f"[INFO] Gemini thinking tokens: {thinking_tokens}")
            cached_tokens = int(getattr(usage, "cached_content_token_count", 0) or 0)
            if cached_tokens:
                typer.echo(f"[INFO] Gemini cache read: {cached_tokens} tokens")
            
            # Get actual search count from grounding metadata when available (Gemini 3 bills per query)
            search_queries = 0
            if search and hasattr(response, "candidates") and response.candidates:
                cand = response.candidates[0]
                gm = getattr(cand, "grounding_metadata", None)
                if gm is not None:
                    wsq = getattr(gm, "web_search_queries", None)
                    if wsq is not None:
                        search_queries = len(wsq) if hasattr(wsq, "__len__") else (1 if wsq else 0)
                if search_queries == 0:
                    search_queries = 1  # Search enabled but no grounding metadata (fallback)
            
            # Track even if token counts are missing (as 0) - we still want the record
            self.track_cost(
                model_name,
                prompt_tokens if prompt_tokens is not None else 0,
                output_tokens if output_tokens is not None else 0,
                search_queries=search_queries,
                cached_tokens=cached_tokens,
            )
        else:
            typer.echo(f"[WARNING] Gemini response has no usage_metadata - token tracking unavailable")

        # Handle response text - may be None if response has no text content
        response_text = getattr(response, "text", None)
        if response_text is None:
            # Try to get text from candidates if available
            if hasattr(response, "candidates") and response.candidates:
                candidate = response.candidates[0]
                if hasattr(candidate, "content") and candidate.content:
                    if hasattr(candidate.content, "parts") and candidate.content.parts:
                        # Extract text from parts
                        text_parts = [
                            part.text for part in candidate.content.parts
                            if hasattr(part, "text") and part.text
                        ]
                        if text_parts:
                            response_text = "".join(text_parts)
            
            # If still None, raise an error with helpful context
            if response_text is None:
                error_msg = "Gemini API returned no text content"
                if hasattr(response, "candidates") and response.candidates:
                    candidate = response.candidates[0]
                    if hasattr(candidate, "finish_reason"):
                        error_msg += f" (finish_reason: {candidate.finish_reason})"
                    if hasattr(candidate, "safety_ratings"):
                        error_msg += f" (safety_ratings: {candidate.safety_ratings})"
                raise RuntimeError(error_msg)
        
        return _return_with_audit(response_text)
