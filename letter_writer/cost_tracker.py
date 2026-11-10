"""
Cost tracking module using Redis for fast atomic operations.

Falls back to in-memory tracking if Redis is unavailable.

Costs are tracked in Redis (or memory) during operation, then batch-inserted to BigQuery:
- On letter completion
- Every 30 minutes (configurable)
- On server shutdown

BigQuery table is partitioned by month and clustered by user_id for efficient queries.
Running totals are read from a materialized view or query.
"""

import atexit
import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, Optional, List

# Load .env before the BIGQUERY_* settings below are read: on the host (the opportunity batch) this
# module is imported before anything else loads it, and the project would be fixed as unset.
from letter_writer import config  # noqa: F401
from letter_writer.clients.base import normalize_config_vendor_key

logger = logging.getLogger(__name__)

# Redis connection (lazy-loaded)
_redis_client = None
_redis_lock = threading.Lock()
_redis_available = None  # None = not checked yet, True/False = checked

# BigQuery client (lazy-loaded)
_bigquery_client = None
_bigquery_lock = threading.Lock()
_bigquery_table_verified = False
_last_bigquery_error: Optional[str] = None
_last_bigquery_error_lock = threading.Lock()

# In-memory fallback storage (thread-safe)
_memory_lock = threading.Lock()
_memory_store: Dict[str, Any] = {
    "total": 0.0,
    "services": {},  # service_name -> {"total": float, "count": int}
    "users": {},     # user_id -> {"total": float, "services": {service_name -> {"total": float, "count": int}}}
    "requests": [],  # List of individual requests for BigQuery insert
    "daily": {},     # date (YYYY-MM-DD) -> {user_id -> total float}
}

# Periodic flush thread
_flush_thread: Optional[threading.Thread] = None
_flush_stop_event = threading.Event()
_flush_started = False

# Redis key prefixes
REDIS_PREFIX = "costs:"
TOTAL_KEY = f"{REDIS_PREFIX}total"
SERVICE_PREFIX = f"{REDIS_PREFIX}service:"
USER_PREFIX = f"{REDIS_PREFIX}user:"
DAILY_KEY_TTL_SECONDS = 60 * 60 * 36  # 36 hours — survives midnight, auto-expires

# Flush interval in seconds (default: 30 minutes)
FLUSH_INTERVAL = int(os.environ.get("COST_FLUSH_INTERVAL_SECONDS", 1800))

# BigQuery configuration
BIGQUERY_PROJECT = os.environ.get("BIGQUERY_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT")
BIGQUERY_DATASET = os.environ.get("BIGQUERY_DATASET", "letter_writer")
BIGQUERY_TABLE = os.environ.get("BIGQUERY_TABLE", "api_costs")


def _is_network_error(exc: BaseException) -> bool:
    """True when the failure is likely transient connectivity (not missing config)."""
    msg = str(exc).lower()
    if "network is unreachable" in msg or "failed to establish a new connection" in msg:
        return True
    if "max retries exceeded" in msg and ("oauth2.googleapis.com" in msg or "bigquery.googleapis.com" in msg):
        return True
    name = type(exc).__name__
    return name in ("ConnectionError", "TransportError", "NewConnectionError", "MaxRetryError")


def _record_bigquery_error(exc: BaseException) -> str:
    """Store the latest BigQuery connectivity error for operators and API consumers."""
    global _last_bigquery_error
    message = str(exc).strip() or type(exc).__name__
    with _last_bigquery_error_lock:
        _last_bigquery_error = message
    logger.warning("BigQuery error recorded: %s", message)
    return message


def get_last_bigquery_error() -> Optional[str]:
    with _last_bigquery_error_lock:
        return _last_bigquery_error


def _clear_bigquery_error() -> None:
    global _last_bigquery_error
    with _last_bigquery_error_lock:
        _last_bigquery_error = None


def _cost_unavailable(error: str, **extra: Any) -> Dict[str, Any]:
    """Structured failure — do not imply total_cost is zero when analytics are down."""
    return {"error": error, "cost_available": False, **extra}


# Mapping from JSON filename (stem) to vendor display name for model pricing API
_CLIENT_JSON_VENDORS = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "gemini": "Google",
    "mistral": "Mistral",
    "grok": "xAI",
    "deepseek": "DeepSeek",
    "local": "Local (LM Studio)",
}


def _parse_price_field(val: Any) -> float:
    """Extract a single price (per 1M tokens) from JSON. Handles Gemini tiered format."""
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict):
        # Use "low" tier for projection (typical for smaller contexts)
        return float(val.get("low", val.get("high", 0.0)) or 0.0)
    return 0.0


def _model_reasoning_efforts(
    vendor_key: str,
    model_cfg: Dict[str, Any],
    defaults: Dict[str, Any],
) -> List[str]:
    """Normalized reasoning/thinking options for the model picker UI."""
    if vendor_key in ("openai", "grok", "deepseek"):
        raw = model_cfg.get("reasoning_efforts") or defaults.get("reasoning_efforts") or []
        return [str(x) for x in raw] if isinstance(raw, list) else []
    if vendor_key == "gemini":
        raw = model_cfg.get("thinking_levels") or defaults.get("thinking_levels") or []
        if not isinstance(raw, list):
            return []
        out: List[str] = []
        for x in raw:
            if x is None or str(x).strip().lower() in ("", "none", "null"):
                out.append("none")
            else:
                out.append(str(x))
        return out
    if vendor_key == "anthropic":
        raw = model_cfg.get("thinking_efforts") or defaults.get("thinking_efforts") or []
        return [str(x) for x in raw] if isinstance(raw, list) else []
    return []


def _supports_search(vendor_key: str, model_id: str, model_cfg: Dict[str, Any], default_search: float) -> bool:
    """Best-effort capability flag for model-level web search support."""
    if vendor_key == "deepseek":
        return False
    if vendor_key == "openai":
        # OpenAI search support is model-specific in this codebase.
        return "search" in model_id

    model_search_raw = model_cfg.get("search")
    if model_search_raw is not None:
        return float(model_search_raw or 0.0) > 0.0
    return default_search > 0.0


def _validated_successor(
    vendor_key: str,
    model_id: str,
    model_cfg: Dict[str, Any],
    models_cfg: Dict[str, Any],
) -> Optional[str]:
    """``superseded_by`` when the later model costs the same or less on both rates.

    Superseded models are grouped under "Other models". A successor that costs
    more on either rate is logged and ignored, so that model stays top level.
    An exact price match is kept: the catalog names the later, more powerful model.
    """
    successor = model_cfg.get("superseded_by")
    if not successor:
        return None
    successor_cfg = models_cfg.get(successor)
    if not isinstance(successor_cfg, dict):
        logger.warning("%s/%s superseded_by unknown model %s", vendor_key, model_id, successor)
        return None
    old_in = _parse_price_field(model_cfg.get("input"))
    old_out = _parse_price_field(model_cfg.get("output"))
    new_in = _parse_price_field(successor_cfg.get("input"))
    new_out = _parse_price_field(successor_cfg.get("output"))
    if new_in > old_in or new_out > old_out:
        logger.warning(
            "%s/%s superseded_by %s, but %s costs more on input or output",
            vendor_key, model_id, successor, successor,
        )
        return None
    return str(successor)


def get_all_model_pricing(search_only: bool = False) -> Dict[str, List[Dict[str, Any]]]:
    """Load model pricing from all client JSON files.

    Returns:
        Dict mapping vendor display name -> list of {"id", "name", "input", "output"}
        where input/output are per-1M-token prices in USD.
    """
    clients_dir = Path(__file__).resolve().parent / "clients"
    if not clients_dir.exists():
        return {}

    result: Dict[str, List[Dict[str, Any]]] = {}
    for json_path in sorted(clients_dir.glob("*.json")):
        vendor_key = normalize_config_vendor_key(json_path.stem)
        vendor_label = _CLIENT_JSON_VENDORS.get(vendor_key, vendor_key.replace("_", " ").title())
        try:
            cfg = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("Failed to load %s: %s", json_path, e)
            continue
        defaults = cfg.get("defaults", {}) if isinstance(cfg, dict) else {}
        default_search = float((defaults.get("search", 0.0) if isinstance(defaults, dict) else 0.0) or 0.0)
        models_cfg = cfg.get("models", {})
        if not isinstance(models_cfg, dict):
            continue
        models = []
        for model_id, model_cfg in models_cfg.items():
            if not isinstance(model_cfg, dict):
                continue
            input_price = _parse_price_field(model_cfg.get("input", 0.0))
            output_price = _parse_price_field(model_cfg.get("output", 0.0))
            free_tier_only = bool(model_cfg.get("free_tier_only", False))
            if input_price == 0 and output_price == 0 and vendor_key != "local" and not free_tier_only:
                continue
            supports_search = _supports_search(vendor_key, model_id, model_cfg, default_search)
            if search_only and not supports_search:
                continue
            # Humanize model id for display: "claude-haiku-4-5" -> "Claude Haiku 4-5"
            name = model_id.replace("-", " ").title()
            reasoning_efforts = _model_reasoning_efforts(vendor_key, model_cfg, defaults)
            models.append({
                "id": model_id,
                "name": name,
                "vendor_key": vendor_key,  # e.g. "gemini", "grok" - for building composite IDs
                "input": round(input_price, 2),
                "output": round(output_price, 2),
                "supports_search": supports_search,
                "reasoning_efforts": reasoning_efforts,
                "superseded_by": _validated_successor(vendor_key, model_id, model_cfg, models_cfg),
                "free_tier_only": free_tier_only,
            })
        if models:
            result[vendor_label] = models

    return result


def _get_redis_client():
    """Get or create Redis client (lazy initialization).
    
    Returns None if Redis is unavailable (will use in-memory fallback).
    """
    global _redis_client, _redis_available
    
    if _redis_available is False:
        return None  # Already checked, Redis not available
    
    if _redis_client is not None:
        return _redis_client
    
    with _redis_lock:
        if _redis_available is False:
            return None
        if _redis_client is not None:
            return _redis_client
        
        try:
            import redis
            
            redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
            _redis_client = redis.from_url(redis_url, decode_responses=True)
            
            # Test connection
            _redis_client.ping()
            _redis_available = True
            logger.info(f"Connected to Redis at {redis_url}")
            
            return _redis_client
            
        except ImportError:
            logger.info("Redis not installed. Using in-memory cost tracking.")
            _redis_available = False
            return None
        except Exception as e:
            logger.info(f"Redis not available ({e}). Using in-memory cost tracking.")
            _redis_available = False
            return None


def _get_bigquery_client():
    """Get or create BigQuery client (lazy initialization)."""
    global _bigquery_client
    
    if _bigquery_client is not None:
        return _bigquery_client
    
    # Skip if no project configured
    if not BIGQUERY_PROJECT:
        return None
    
    with _bigquery_lock:
        if _bigquery_client is not None:
            return _bigquery_client
        
        # Re-check inside lock
        if not BIGQUERY_PROJECT:
            return None
        
        try:
            from google.cloud import bigquery
            
            _bigquery_client = bigquery.Client(project=BIGQUERY_PROJECT)
            logger.info(f"Connected to BigQuery project: {BIGQUERY_PROJECT}")
            return _bigquery_client
            
        except ImportError as e:
            _record_bigquery_error(e)
            logger.warning("google-cloud-bigquery not installed. BigQuery flush disabled.")
            return None
        except Exception as e:
            _record_bigquery_error(e)
            logger.warning(f"BigQuery not available: {e}")
            return None


def _ensure_bigquery_table():
    """Ensure the BigQuery table exists with proper schema and partitioning.
    
    Schema is defined in bigquery_schema.py for version control.
    """
    global _bigquery_table_verified

    if _bigquery_table_verified:
        return True

    client = _get_bigquery_client()
    if client is None:
        return False
    
    try:
        from google.cloud import bigquery
        from google.api_core import exceptions as gcp_exceptions
        from .bigquery_schema import get_bigquery_schema, TABLE_CONFIG
        
        table_id = f"{BIGQUERY_PROJECT}.{BIGQUERY_DATASET}.{BIGQUERY_TABLE}"
        
        # Check if table exists
        try:
            client.get_table(table_id)
            _bigquery_table_verified = True
            _clear_bigquery_error()
            return True
        except gcp_exceptions.NotFound:
            pass  # Table doesn't exist, create it
        except Exception as e:
            if _is_network_error(e):
                _record_bigquery_error(e)
                return False
            raise
        
        # Create dataset if needed
        dataset_id = f"{BIGQUERY_PROJECT}.{BIGQUERY_DATASET}"
        try:
            client.get_dataset(dataset_id)
        except Exception:
            dataset = bigquery.Dataset(dataset_id)
            dataset.location = os.environ.get("BIGQUERY_LOCATION", "EU")
            client.create_dataset(dataset, exists_ok=True)
            logger.info(f"Created BigQuery dataset: {dataset_id} in location {dataset.location}")
        
        # Create table with schema from bigquery_schema.py
        schema = get_bigquery_schema()
        table = bigquery.Table(table_id, schema=schema)
        table.description = TABLE_CONFIG["description"]
        
        # Partition by month (using timestamp field)
        partition_type = getattr(
            bigquery.TimePartitioningType,
            TABLE_CONFIG["partitioning"]["type"]
        )
        table.time_partitioning = bigquery.TimePartitioning(
            type_=partition_type,
            field=TABLE_CONFIG["partitioning"]["field"],
        )
        
        # Cluster by user_id, service for efficient queries
        table.clustering_fields = TABLE_CONFIG["clustering"]
        
        client.create_table(table)
        logger.info(f"Created BigQuery table: {table_id} (partitioned by month, clustered by {', '.join(TABLE_CONFIG['clustering'])})")
        
        _bigquery_table_verified = True
        _clear_bigquery_error()
        return True
        
    except Exception as e:
        _record_bigquery_error(e)
        logger.error(f"Error ensuring BigQuery table: {e}")
        return False


def _ensure_flush_thread():
    """Ensure the periodic flush thread is running."""
    global _flush_thread, _flush_started
    
    if _flush_started:
        return
    
    with _redis_lock:
        if _flush_started:
            return
        
        _flush_stop_event.clear()
        _flush_thread = threading.Thread(target=_periodic_flush_worker, daemon=True)
        _flush_thread.start()
        _flush_started = True
        
        # Register shutdown hook
        atexit.register(_shutdown_flush)
        
        logger.info(f"Started periodic cost flush thread (interval: {FLUSH_INTERVAL}s)")


def _periodic_flush_worker():
    """Worker thread that flushes costs to BigQuery periodically."""
    while not _flush_stop_event.is_set():
        # Wait for the interval (or until stopped)
        if _flush_stop_event.wait(timeout=FLUSH_INTERVAL):
            break  # Stop event was set
        
        try:
            logger.info("Periodic cost flush triggered")
            result = flush_costs_to_bigquery()
            if result.get("status") == "error":
                logger.error("Periodic cost flush failed: %s", result.get("error"))
        except Exception as e:
            _record_bigquery_error(e)
            logger.error(f"Error in periodic cost flush: {e}")


def _shutdown_flush():
    """Shutdown hook: flush all costs to BigQuery before exit."""
    global _flush_stop_event
    
    logger.info("Server shutdown: flushing costs to BigQuery...")
    _flush_stop_event.set()
    
    try:
        flush_costs_to_bigquery()
        logger.info("Cost flush completed on shutdown")
    except Exception as e:
        logger.error(f"Error flushing costs on shutdown: {e}")


def calculate_translation_cost(character_count: int) -> float:
    """Calculate Google Translate API cost.
    
    Google Translate charges $20 per million characters.
    
    Args:
        character_count: Total number of characters translated
    
    Returns:
        Cost in USD
    """
    return (character_count / 1_000_000) * 20.0


def _track_in_memory(
    user_id: str,
    phase: str,
    vendor: str,
    cost: float,
    metadata: Optional[Dict[str, Any]] = None,
    input_tokens: Optional[int] = None,
    output_tokens: Optional[int] = None,
    search_queries: Optional[int] = None,
    cached_tokens: Optional[int] = None,
) -> None:
    """Track cost in memory (fallback when Redis unavailable).

    Each request is stored with (user_id, phase, vendor) - aggregation happens in BigQuery.
    """
    with _memory_lock:
        # Update global total for quick pending cost display
        _memory_store["total"] += cost

        # Merge cached_tokens into metadata so it is stored and reportable
        meta = dict(metadata) if metadata else {}
        if cached_tokens is not None and cached_tokens > 0:
            meta["cached_tokens"] = cached_tokens

        request_data = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "user_id": user_id,
            "phase": phase,
            "vendor": vendor,
            "cost": cost,
            "request_count": 1,
            "metadata": meta,
            "id": uuid.uuid4().hex,
        }
        if input_tokens is not None:
            request_data["input_tokens"] = input_tokens
        if output_tokens is not None:
            request_data["output_tokens"] = output_tokens
        if search_queries is not None and search_queries > 0:
            request_data["search_queries"] = search_queries
        if meta and "character_count" in meta:
            request_data["character_count"] = meta["character_count"]

        _memory_store["requests"].append(request_data)

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today not in _memory_store["daily"]:
            _memory_store["daily"][today] = {}
        _memory_store["daily"][today][user_id] = (
            _memory_store["daily"][today].get(user_id, 0.0) + cost
        )


def _track_in_redis(
    redis_client,
    user_id: str,
    phase: str,
    vendor: str,
    cost: float,
    metadata: Optional[Dict[str, Any]] = None,
    input_tokens: Optional[int] = None,
    output_tokens: Optional[int] = None,
    search_queries: Optional[int] = None,
    cached_tokens: Optional[int] = None,
) -> None:
    """Track cost in Redis using atomic operations.

    Each request is stored with (user_id, phase, vendor) - aggregation happens in BigQuery.
    Redis just keeps a running total for quick display and queues requests for batch insert.
    """
    import json

    try:
        pipe = redis_client.pipeline()

        pipe.incrbyfloat(TOTAL_KEY, cost)
        pipe.incrbyfloat(f"{USER_PREFIX}{user_id}:total", cost)
        pipe.sadd(f"{REDIS_PREFIX}users", user_id)

        meta = dict(metadata) if metadata else {}
        if cached_tokens is not None and cached_tokens > 0:
            meta["cached_tokens"] = cached_tokens

        request_data = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "user_id": user_id,
            "phase": phase,
            "vendor": vendor,
            "cost": cost,
            "request_count": 1,
            "metadata": meta,
            "id": uuid.uuid4().hex,
        }
        if input_tokens is not None:
            request_data["input_tokens"] = input_tokens
        if output_tokens is not None:
            request_data["output_tokens"] = output_tokens
        if search_queries is not None and search_queries > 0:
            request_data["search_queries"] = search_queries
        if meta and "character_count" in meta:
            request_data["character_count"] = meta["character_count"]

        pipe.rpush(f"{REDIS_PREFIX}requests", json.dumps(request_data))

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        daily_key = f"{USER_PREFIX}{user_id}:daily:{today}"
        pipe.incrbyfloat(daily_key, cost)
        pipe.expire(daily_key, DAILY_KEY_TTL_SECONDS)

        pipe.execute()

    except Exception as e:
        logger.warning("Redis cost track failed, falling back to memory: %s", e)
        _track_in_memory(
            user_id, phase, vendor, cost, metadata, input_tokens, output_tokens, search_queries, cached_tokens
        )


def track_api_cost(
    user_id: str,
    phase: str,
    vendor: str,
    cost: float,
    metadata: Optional[Dict[str, Any]] = None,
    input_tokens: Optional[int] = None,
    output_tokens: Optional[int] = None,
    search_queries: Optional[int] = None,
    cached_tokens: Optional[int] = None,
) -> None:
    """Track cost for an API call.

    Uses Redis if available, otherwise falls back to in-memory tracking.

    Args:
        user_id: User ID (required - all API calls require authentication)
        phase: Processing phase (background, draft, feedback, feedback_review, refine, translate, extract)
        vendor: AI vendor (openai, anthropic, gemini, etc.)
        cost: Cost in USD
        metadata: Additional metadata (character_count for translate, etc.)
        input_tokens: Number of input/prompt tokens (for AI services)
        output_tokens: Number of output/completion tokens (for AI services)
        search_queries: Number of web/grounding search calls (Gemini, Grok)
        cached_tokens: Number of prompt tokens served from cache (e.g. OpenAI prompt cache)
    """
    # Be defensive: callers sometimes forget to pass a phase.
    # We still want the spend recorded, just attributed to "unknown".
    phase = (phase or "").strip() or "unknown"
    _ensure_flush_thread()

    redis_client = _get_redis_client()

    try:
        if redis_client is not None:
            _track_in_redis(
                redis_client, user_id, phase, vendor, cost, metadata,
                input_tokens, output_tokens, search_queries, cached_tokens,
            )
            logger.info("Cost tracked (Redis): user_id=%s phase=%s vendor=%s cost=%.6f", user_id, phase, vendor, cost)
        else:
            _track_in_memory(
                user_id, phase, vendor, cost, metadata,
                input_tokens, output_tokens, search_queries, cached_tokens,
            )
            logger.info("Cost tracked (memory): user_id=%s phase=%s vendor=%s cost=%.6f", user_id, phase, vendor, cost)
    except Exception as e:
        logger.error("Cost tracking failed: user_id=%s phase=%s vendor=%s cost=%.6f error=%s", user_id, phase, vendor, cost, e)
        raise


def _get_summary_from_memory() -> Dict[str, Any]:
    """Get pending cost summary from in-memory store.
    
    Returns just the pending totals - detailed aggregation happens in BigQuery.
    """
    with _memory_lock:
        # Aggregate pending requests by user
        pending_by_user = {}
        for req in _memory_store["requests"]:
            uid = req.get("user_id", "anonymous")
            if uid not in pending_by_user:
                pending_by_user[uid] = 0.0
            pending_by_user[uid] += req.get("cost", 0.0)
        
        return {
            "pending_cost": _memory_store["total"],
            "pending_requests": len(_memory_store["requests"]),
            "pending_by_user": pending_by_user,
            "storage": "memory"
        }


def _get_summary_from_redis(redis_client) -> Dict[str, Any]:
    """Get pending cost summary from Redis.
    
    Returns just the pending totals - detailed aggregation happens in BigQuery.
    """
    try:
        # Get pending totals by user
        users = redis_client.smembers(f"{REDIS_PREFIX}users") or set()
        pending_by_user = {}
        for user_id in users:
            user_total = float(redis_client.get(f"{USER_PREFIX}{user_id}:total") or 0)
            if user_total > 0:
                pending_by_user[user_id] = user_total
        
        return {
            "pending_cost": float(redis_client.get(TOTAL_KEY) or 0),
            "pending_requests": redis_client.llen(f"{REDIS_PREFIX}requests"),
            "pending_by_user": pending_by_user,
            "storage": "redis"
        }
        
    except Exception as e:
        logger.error(f"Error getting cost summary from Redis: {e}")
        # Fall back to memory
        return _get_summary_from_memory()


def get_cost_summary() -> Dict[str, Any]:
    """Get current cost summary (pending data not yet flushed to BigQuery).
    
    Returns data from Redis if available, otherwise from memory.
    
    Returns:
        Dictionary with cost summary
    """
    redis_client = _get_redis_client()
    
    if redis_client is not None:
        summary = _get_summary_from_redis(redis_client)
        logger.debug("Cost summary (Redis): pending_cost=%.4f pending_requests=%s", summary.get("pending_cost", 0), summary.get("pending_requests", 0))
    else:
        summary = _get_summary_from_memory()
        logger.debug("Cost summary (memory): pending_cost=%.4f pending_requests=%s", summary.get("pending_cost", 0), summary.get("pending_requests", 0))

    last_error = get_last_bigquery_error()
    if last_error:
        summary = dict(summary)
        summary["last_bigquery_error"] = last_error
    return summary


def get_user_monthly_cost(user_id: str, months_back: int = 1) -> Dict[str, Any]:
    """Get user's total cost from BigQuery for the last N months.
    
    This queries the partitioned BigQuery table efficiently.
    
    Args:
        user_id: User ID to query
        months_back: Number of months to look back (default: 1)
    
    Returns:
        Dictionary with total_cost, by_phase, by_vendor breakdown, and period info
    """
    client = _get_bigquery_client()
    if client is None:
        err = get_last_bigquery_error() or "BigQuery not configured or client unavailable"
        logger.warning("get_user_monthly_cost: BigQuery unavailable for user_id=%s: %s", user_id, err)
        return _cost_unavailable(err)
    
    # Ensure table exists before querying
    if not _ensure_bigquery_table():
        err = get_last_bigquery_error() or "BigQuery table not available"
        logger.warning("get_user_monthly_cost: %s (user_id=%s)", err, user_id)
        return _cost_unavailable(err)
    
    try:
        from google.cloud import bigquery
        
        # Query for phase breakdown
        # letter_count = number of extract rows = one per document
        phase_query = f"""
        SELECT
            phase,
            SUM(cost) as total_cost,
            SUM(request_count) as total_requests,
            SUM(COALESCE(input_tokens, 0)) as input_tokens,
            SUM(COALESCE(output_tokens, 0)) as output_tokens
        FROM `{BIGQUERY_PROJECT}.{BIGQUERY_DATASET}.{BIGQUERY_TABLE}`
        WHERE user_id = @user_id
          AND timestamp >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL @months_back MONTH))
        GROUP BY phase
        """

        letter_count_query = f"""
        SELECT COUNT(*) as letter_count
        FROM `{BIGQUERY_PROJECT}.{BIGQUERY_DATASET}.{BIGQUERY_TABLE}`
        WHERE user_id = @user_id
          AND phase = 'extract'
          AND timestamp >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL @months_back MONTH))
        """

        # Query for vendor breakdown
        # letter_count = number of refine rows for that vendor = proxy for documents processed by it
        vendor_query = f"""
        SELECT
            vendor,
            SUM(cost) as total_cost,
            SUM(request_count) as total_requests,
            SUM(COALESCE(input_tokens, 0)) as input_tokens,
            SUM(COALESCE(output_tokens, 0)) as output_tokens,
            COUNTIF(phase = 'refine') as letter_count
        FROM `{BIGQUERY_PROJECT}.{BIGQUERY_DATASET}.{BIGQUERY_TABLE}`
        WHERE user_id = @user_id
          AND timestamp >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL @months_back MONTH))
        GROUP BY vendor
        """

        # Query for vendor × phase matrix
        vendor_phase_query = f"""
        SELECT
            vendor,
            phase,
            SUM(cost) as total_cost
        FROM `{BIGQUERY_PROJECT}.{BIGQUERY_DATASET}.{BIGQUERY_TABLE}`
        WHERE user_id = @user_id
          AND timestamp >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL @months_back MONTH))
        GROUP BY vendor, phase
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("user_id", "STRING", user_id),
                bigquery.ScalarQueryParameter("months_back", "INT64", months_back),
            ]
        )

        # Run all queries
        phase_results = client.query(phase_query, job_config=job_config).result()
        letter_count_results = client.query(letter_count_query, job_config=job_config).result()
        vendor_results = client.query(vendor_query, job_config=job_config).result()
        vendor_phase_results = client.query(vendor_phase_query, job_config=job_config).result()

        letter_count = int(next(iter(letter_count_results)).letter_count or 0)

        total_cost = 0.0
        total_requests = 0
        total_input_tokens = 0
        total_output_tokens = 0
        by_phase = {}
        by_vendor = {}
        by_vendor_phase: Dict[str, Dict[str, float]] = {}  # {vendor: {phase: cost}}

        for row in phase_results:
            phase_cost = float(row.total_cost or 0)
            total_cost += phase_cost
            total_requests += int(row.total_requests or 0)
            total_input_tokens += int(row.input_tokens or 0)
            total_output_tokens += int(row.output_tokens or 0)
            by_phase[row.phase] = {
                "total_cost": phase_cost,
                "request_count": int(row.total_requests or 0),
                "input_tokens": int(row.input_tokens or 0),
                "output_tokens": int(row.output_tokens or 0),
                "letter_count": letter_count,
                "cost_per_letter": (phase_cost / letter_count) if letter_count else None,
            }

        for row in vendor_results:
            vendor_cost = float(row.total_cost or 0)
            vendor_letters = int(row.letter_count or 0)
            by_vendor[row.vendor] = {
                "total_cost": vendor_cost,
                "request_count": int(row.total_requests or 0),
                "input_tokens": int(row.input_tokens or 0),
                "output_tokens": int(row.output_tokens or 0),
                "letter_count": vendor_letters,
                "cost_per_letter": (vendor_cost / vendor_letters) if vendor_letters else None,
            }

        for row in vendor_phase_results:
            by_vendor_phase.setdefault(row.vendor, {})[row.phase] = float(row.total_cost or 0)

        _clear_bigquery_error()
        logger.debug("get_user_monthly_cost: user_id=%s months_back=%s total_cost=%.4f from BigQuery", user_id, months_back, total_cost)
        return {
            "cost_available": True,
            "user_id": user_id,
            "period_months": months_back,
            "total_cost": total_cost,
            "total_requests": total_requests,
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "letter_count": letter_count,
            "by_phase": by_phase,
            "by_vendor": by_vendor,
            "by_vendor_phase": by_vendor_phase,
        }
        
    except Exception as e:
        msg = _record_bigquery_error(e)
        logger.error("get_user_monthly_cost failed: user_id=%s error=%s", user_id, msg)
        return _cost_unavailable(msg)


def get_global_monthly_cost(months_back: int = 1) -> Dict[str, Any]:
    """Get global cost statistics from BigQuery for the last N months.
    
    Args:
        months_back: Number of months to look back (default: 1)
    
    Returns:
        Dictionary with total_cost, by_vendor, by_user breakdown
    """
    client = _get_bigquery_client()
    if client is None:
        return _cost_unavailable(get_last_bigquery_error() or "BigQuery not available")
    
    # Ensure table exists before querying
    if not _ensure_bigquery_table():
        return _cost_unavailable(get_last_bigquery_error() or "BigQuery table not available")
    
    try:
        from google.cloud import bigquery
        
        # Get totals by vendor
        query = f"""
        SELECT 
            vendor,
            SUM(cost) as total_cost,
            SUM(request_count) as total_requests,
            COUNT(DISTINCT user_id) as unique_users
        FROM `{BIGQUERY_PROJECT}.{BIGQUERY_DATASET}.{BIGQUERY_TABLE}`
        WHERE timestamp >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL @months_back MONTH))
        GROUP BY vendor
        ORDER BY total_cost DESC
        """
        
        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("months_back", "INT64", months_back),
            ]
        )
        
        results = client.query(query, job_config=job_config).result()
        
        total_cost = 0.0
        total_requests = 0
        by_vendor = {}
        
        for row in results:
            vendor_cost = float(row.total_cost or 0)
            vendor_requests = int(row.total_requests or 0)
            total_cost += vendor_cost
            total_requests += vendor_requests
            by_vendor[row.vendor] = {
                "total_cost": vendor_cost,
                "request_count": vendor_requests,
                "unique_users": row.unique_users
            }
        
        _clear_bigquery_error()
        return {
            "cost_available": True,
            "period_months": months_back,
            "total_cost": total_cost,
            "total_requests": total_requests,
            "by_vendor": by_vendor
        }
        
    except Exception as e:
        msg = _record_bigquery_error(e)
        logger.error(f"Error querying BigQuery for global costs: {msg}")
        return _cost_unavailable(msg)


def get_user_daily_costs(user_id: str, months_back: int = 1) -> Dict[str, Any]:
    """Get user's daily cost breakdown from BigQuery.
    
    Args:
        user_id: User ID to query
        months_back: Number of months to look back (default: 1)
    
    Returns:
        Dictionary with daily breakdown
    """
    client = _get_bigquery_client()
    if client is None:
        return _cost_unavailable(get_last_bigquery_error() or "BigQuery not available", days=[])
    
    # Ensure table exists before querying
    if not _ensure_bigquery_table():
        return _cost_unavailable(get_last_bigquery_error() or "BigQuery table not available", days=[])
    
    try:
        from google.cloud import bigquery
        
        query = f"""
        SELECT
            DATE(timestamp) as date,
            SUM(cost) as total_cost,
            SUM(request_count) as request_count,
            COUNTIF(phase = 'extract') as letter_count
        FROM `{BIGQUERY_PROJECT}.{BIGQUERY_DATASET}.{BIGQUERY_TABLE}`
        WHERE user_id = @user_id
          AND timestamp >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL @months_back MONTH))
        GROUP BY DATE(timestamp)
        ORDER BY date DESC
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("user_id", "STRING", user_id),
                bigquery.ScalarQueryParameter("months_back", "INT64", months_back),
            ]
        )

        results = client.query(query, job_config=job_config).result()

        days = []
        for row in results:
            letter_count = int(row.letter_count or 0)
            day_cost = float(row.total_cost or 0)
            days.append({
                "date": row.date.isoformat() if row.date else None,
                "total_cost": day_cost,
                "request_count": int(row.request_count or 0),
                "letter_count": letter_count,
                "cost_per_letter": (day_cost / letter_count) if letter_count else None,
            })
        
        _clear_bigquery_error()
        return {
            "cost_available": True,
            "user_id": user_id,
            "period_months": months_back,
            "days": days,
        }
        
    except Exception as e:
        msg = _record_bigquery_error(e)
        logger.error(f"Error querying BigQuery for daily costs: {msg}")
        return _cost_unavailable(msg, days=[])


def get_user_today_cost(user_id: str) -> float:
    """Return total spend for user today (UTC) from Redis daily key + in-memory fallback.

    The daily Redis key accumulates across flushes (never reset by flush) and
    expires automatically after 36 h.  This gives a fast O(1) limit check.
    """
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    redis_client = _get_redis_client()
    if redis_client is not None:
        try:
            val = redis_client.get(f"{USER_PREFIX}{user_id}:daily:{today}")
            return float(val or 0.0)
        except Exception as exc:
            logger.warning("Redis get_user_today_cost failed for user=%s: %s", user_id, exc)
    # In-memory fallback
    with _memory_lock:
        return float(_memory_store.get("daily", {}).get(today, {}).get(user_id, 0.0))


FLUSHING_KEY = f"{REDIS_PREFIX}flushing"
FLUSH_LOCK_KEY = f"{REDIS_PREFIX}flush_lock"
FLUSH_LOCK_TTL_SECONDS = 120


def _get_pending_requests_from_memory() -> List[Dict[str, Any]]:
    """Get pending requests from memory store."""
    with _memory_lock:
        return _memory_store["requests"].copy()


def _get_pending_requests_from_redis(redis_client) -> List[Dict[str, Any]]:
    """Read (without removing) the pending requests in Redis."""
    try:
        return [json.loads(r) for r in redis_client.lrange(f"{REDIS_PREFIX}requests", 0, -1)]
    except Exception as e:
        logger.error(f"Error getting pending requests from Redis: {e}")
        return []


def _claim_redis_batch(redis_client) -> List[Dict[str, Any]]:
    """Move the pending list to a private key, so rows tracked while the flush runs are kept for the
    next one. A leftover private list from a failed flush is retried first (row ids dedupe it)."""
    requests_key = f"{REDIS_PREFIX}requests"
    if not redis_client.exists(FLUSHING_KEY) and redis_client.exists(requests_key):
        redis_client.rename(requests_key, FLUSHING_KEY)
    return [json.loads(r) for r in redis_client.lrange(FLUSHING_KEY, 0, -1)]


def _row_id(req: Dict[str, Any]) -> str:
    """Stable per row, so BigQuery drops a row that a retried flush inserts twice."""
    return req.get("id") or hashlib.sha1(json.dumps(req, sort_keys=True, default=str).encode()).hexdigest()


def _settle_redis(redis_client, rows: List[Dict[str, Any]]) -> None:
    """After a successful insert: take the flushed rows off the pending totals and drop the private list."""
    per_user: Dict[str, float] = {}
    for r in rows:
        uid = r.get("user_id", "anonymous")
        per_user[uid] = per_user.get(uid, 0.0) + float(r.get("cost", 0.0))
    pipe = redis_client.pipeline()
    pipe.incrbyfloat(TOTAL_KEY, -sum(per_user.values()))
    for uid, cost in per_user.items():
        pipe.incrbyfloat(f"{USER_PREFIX}{uid}:total", -cost)
    pipe.delete(FLUSHING_KEY)
    pipe.execute()


def _settle_memory(rows: List[Dict[str, Any]]) -> None:
    """Drop the flushed rows (the oldest ones; new rows are only appended)."""
    with _memory_lock:
        del _memory_store["requests"][: len(rows)]
        _memory_store["total"] = max(0.0, _memory_store["total"] - sum(float(r.get("cost", 0.0)) for r in rows))


def flush_costs_to_bigquery(reset_after_flush: bool = True, save_completing_user_id: Optional[str] = None) -> Dict[str, Any]:
    """Flush accumulated costs from Redis/memory to BigQuery.

    Inserts individual request rows to the partitioned BigQuery table. Only one flush runs at a time
    across workers (Redis lock), and rows tracked during a flush stay for the next one.

    Args:
        reset_after_flush: If True, remove the flushed rows after a successful insert
        save_completing_user_id: If set, rows for this user get document_saved=True; others get False.
                                 Used when flushing on letter completion.

    Returns:
        Summary of what was flushed
    """
    redis_client = _get_redis_client()
    locked = False
    if redis_client is not None and reset_after_flush:
        try:
            locked = bool(redis_client.set(FLUSH_LOCK_KEY, "1", nx=True, ex=FLUSH_LOCK_TTL_SECONDS))
        except Exception as e:
            return {"status": "error", "error": f"Redis flush lock failed: {e}"}
        if not locked:
            return {"status": "skipped", "reason": "Another flush is running", "rows_inserted": 0}
    try:
        return _flush_pending(redis_client, reset_after_flush, save_completing_user_id)
    finally:
        if locked:
            try:
                redis_client.delete(FLUSH_LOCK_KEY)
            except Exception:
                pass  # the lock expires on its own


def _flush_pending(redis_client, reset_after_flush: bool, save_completing_user_id: Optional[str]) -> Dict[str, Any]:
    redis_rows: List[Dict[str, Any]] = []
    if redis_client is not None:
        try:
            redis_rows = _claim_redis_batch(redis_client) if reset_after_flush else _get_pending_requests_from_redis(redis_client)
        except Exception as e:
            logger.error("Cost flush: reading Redis failed: %s", e)
            return {"status": "error", "error": str(e)}
    memory_rows = _get_pending_requests_from_memory()  # rows tracked here while Redis was failing
    pending_requests = redis_rows + memory_rows

    if not pending_requests:
        logger.info("Cost flush skipped: no pending costs to flush")
        return {"status": "skipped", "reason": "No costs to flush", "rows_inserted": 0}

    client = _get_bigquery_client()
    if client is None:
        err = get_last_bigquery_error() or "BigQuery not available"
        logger.warning("Cost flush failed: %s (rows_pending=%s)", err, len(pending_requests))
        return {"status": "error", "error": err, "rows_pending": len(pending_requests)}

    try:
        if not _ensure_bigquery_table():
            err = get_last_bigquery_error() or "Failed to create or reach BigQuery table"
            return {"status": "error", "error": err, "rows_pending": len(pending_requests)}

        table_id = f"{BIGQUERY_PROJECT}.{BIGQUERY_DATASET}.{BIGQUERY_TABLE}"

        rows_to_insert = []
        for req in pending_requests:
            row = {
                "timestamp": req["timestamp"],
                "user_id": req.get("user_id", "anonymous"),
                "phase": req["phase"],
                "vendor": req["vendor"],
                "cost": req["cost"],
                "request_count": req.get("request_count", 1),
            }
            if "input_tokens" in req:
                row["input_tokens"] = req["input_tokens"]
            if "output_tokens" in req:
                row["output_tokens"] = req["output_tokens"]
            if "character_count" in req:
                row["character_count"] = req["character_count"]
            if "search_queries" in req and req["search_queries"] is not None:
                row["search_queries"] = req["search_queries"]
            if save_completing_user_id is not None:
                row["document_saved"] = req.get("user_id") == save_completing_user_id

            rows_to_insert.append(row)

        # Failed or partial inserts leave the rows pending; the retry reuses the same row ids.
        errors = client.insert_rows_json(table_id, rows_to_insert, row_ids=[_row_id(r) for r in pending_requests])

        if errors:
            logger.error("Cost flush BigQuery insert errors: %s (rows_attempted=%s)", errors[:5], len(rows_to_insert))
            return {
                "status": "partial",
                "rows_attempted": len(rows_to_insert),
                "errors": errors[:5],  # Limit error output
            }

        total_cost = sum(r["cost"] for r in rows_to_insert)
        _clear_bigquery_error()
        logger.info("Cost flush success: rows_inserted=%s total_cost=%.4f", len(rows_to_insert), total_cost)

        if reset_after_flush:
            if redis_client is not None and redis_rows:
                _settle_redis(redis_client, redis_rows)
            if memory_rows:
                _settle_memory(memory_rows)

        return {
            "status": "success",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "rows_inserted": len(rows_to_insert),
            "total_cost_flushed": total_cost,
        }

    except Exception as e:
        err = _record_bigquery_error(e)
        logger.error("Cost flush failed: %s (rows_pending=%s)", err, len(pending_requests))
        return {"status": "error", "error": err, "rows_pending": len(pending_requests)}


def flush_on_letter_completion(user_id: str) -> Dict[str, Any]:
    """Trigger a flush when a letter is completed.
    
    This ensures the user's costs are recorded immediately when they finish.
    
    Args:
        user_id: The user who completed the letter
    
    Returns:
        Flush result summary
    """
    logger.info(f"Letter completion flush triggered for user {user_id}")
    return flush_costs_to_bigquery(reset_after_flush=True, save_completing_user_id=user_id)
