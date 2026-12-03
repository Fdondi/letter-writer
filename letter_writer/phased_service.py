from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, cast
from uuid import uuid4
from threading import Lock

from langsmith import traceable
from openai import OpenAI

from .client import get_client
from .clients.base import ModelVendor, ModelRole
from .feedback_checks import (
    accuracy_check,
    company_fit_check,
    goal_fit_check,
    human_check,
    instruction_check,
    normalize_feedback_map,
    precision_check,
    run_phased_feedback_checks,
    user_fit_check,
)
from .instructions import (
    company_research,
    get_structure_instructions,
    resolve_search_instructions,
)
from .job_extraction import MissingCVError, extract_job_metadata
from .letter_generation import fancy_letter, generate_letter, generate_letter_plan
from .rewrite import rewrite_letter
from .feedback_review import (
    FEEDBACK_REVIEW_PHASE,
    merge_input_clusters_across_session_vendors,
    review_feedback_for_vendor,
)
from .cost_tracker import track_api_cost
from .retrieval import retrieve_similar_job_offers, select_top_documents
from .session_store import get_session as get_session_from_store, save_session
from .firestore_store import get_collection, get_user_data
from .typed_shapes import TopDocument
from .personal_data_sections import (
    format_agent_feedback_context_for_prompt,
    get_agent_feedback_context,
    get_phase_model_overrides,
)
from .call_context import bind_vendor_role_overrides
from .phase_model_settings import resolve_client_model_role
from .language_settings import build_language_system_prefix

logger = logging.getLogger(__name__)


def _bind_user_model_overrides(user_id: Optional[str]) -> None:
    if not user_id:
        return
    bind_vendor_role_overrides(get_user_data(user_id, use_cache=True) or {})


def _phase_model_role_for_call(
    vendor: ModelVendor,
    phase_role: str,
    user_id: Optional[str],
) -> ModelRole | str:
    if not user_id:
        return ModelRole(phase_role)
    user_data = get_user_data(user_id, use_cache=True) or {}
    overrides = get_phase_model_overrides(user_data)
    return resolve_client_model_role(vendor.value, phase_role, overrides)


@dataclass
class PhaseCost:
    """Cost and token tracking for a single phase."""
    cost: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    search_queries: int = 0


@dataclass
class VendorPhaseState:
    top_docs: List[TopDocument] = field(default_factory=list)
    company_report: Optional[str] = None
    letter_plan: Optional[str] = None
    draft_letter: Optional[str] = None
    known_weaknesses: List[Dict[str, Any]] = field(default_factory=list)
    final_letter: Optional[str] = None
    feedback: Dict[str, Any] = field(default_factory=dict)
    # Legacy aggregate fields (for backward compatibility)
    cost: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    # Per-phase cost tracking
    phase_costs: Dict[str, PhaseCost] = field(default_factory=dict)
    
    def add_phase_cost(self, phase: str, cost: float, input_tokens: int, output_tokens: int, search_queries: int = 0):
        """Add cost for a specific phase."""
        if phase not in self.phase_costs:
            self.phase_costs[phase] = PhaseCost()
        self.phase_costs[phase].cost += cost
        self.phase_costs[phase].input_tokens += input_tokens
        self.phase_costs[phase].output_tokens += output_tokens
        self.phase_costs[phase].search_queries += search_queries
        # Also update legacy totals
        self.cost += cost
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens


@dataclass
class SessionState:
    session_id: str
    job_text: str
    cv_text: str
    search_result: List[dict]  # Changed from List[ScoredPoint] to List[dict] for Firestore
    # Example letters chosen on job intake (persisted via POST /phases/session/ only).
    selected_top_docs: List[TopDocument] = field(default_factory=list)
    style_instructions: str = ""
    structure_instructions: str = ""
    vendors: Dict[str, VendorPhaseState] = field(default_factory=dict)
    metadata: Dict[str, Dict[str, str]] = field(default_factory=dict)  # vendor -> extraction
    # vendors_list is deprecated - derive from vendors.keys() or metadata.keys() instead
    vendors_list: List[ModelVendor] = field(default_factory=list)
    
    def get_vendors_with_data(self) -> List[ModelVendor]:
        """Get list of vendors that have data (either in vendors dict or metadata)."""
        vendor_names = set(self.vendors.keys()) | set(self.metadata.keys())
        return [ModelVendor(v) for v in vendor_names if v]


# Keep SESSION_LOCK for thread safety, but sessions are now stored in Firestore
SESSION_LOCK = Lock()


def _session_selected_top_docs(session: SessionState) -> List[TopDocument]:
    """User-chosen RAG examples from job intake; empty means use vendor state / rerank."""
    raw = getattr(session, "selected_top_docs", None) or []
    if not isinstance(raw, list) or len(raw) == 0:
        return []
    return cast(List[TopDocument], list(raw))


def _resolve_top_docs_for_phases(session: SessionState, state: VendorPhaseState) -> List[TopDocument]:
    picked = _session_selected_top_docs(session)
    if picked:
        return picked
    return list(state.top_docs or [])


@dataclass
class DraftInputs:
    """Everything a draft-style generation call needs, resolved from the session."""

    cv_text: str
    job_text: str
    company_report: str
    top_docs: List[TopDocument]
    style_instructions: str
    additional_user_info: str
    hire_problem: str
    language_prefix: str
    # Flat list of key competences extracted from the job (used to tag letter paragraphs).
    key_competences: List[str] = field(default_factory=list)


def resolve_draft_inputs(
    session: SessionState,
    state: VendorPhaseState,
    vendor: ModelVendor,
    user_id: Optional[str],
    *,
    company_report_override: Optional[str] = None,
    style_instructions: str = "",
) -> DraftInputs:
    """Shared context for draft (vendor flow) and paragraph-flow generation."""
    return DraftInputs(
        cv_text=session.cv_text,
        job_text=session.job_text,
        company_report=company_report_override or state.company_report or "",
        top_docs=_resolve_top_docs_for_phases(session, state),
        style_instructions=style_instructions or session.style_instructions,
        # User notes for this job plus persisted feedback Q&A (agent_feedback_context in profile)
        additional_user_info=get_effective_additional_user_info(session.metadata, vendor, user_id),
        hire_problem=str(get_metadata_field(session.metadata, vendor, "hire_problem", "") or ""),
        language_prefix=language_prefix_for_session(session.metadata, vendor, user_id),
        key_competences=_metadata_string_list(session.metadata, vendor, "requirements", fallback_field="competences"),
    )


def _metadata_string_list(metadata: dict, vendor: ModelVendor, field_name: str, fallback_field: Optional[str] = None) -> List[str]:
    """A metadata field as a flat string list: list values pass through, dict values use their keys.

    Checks vendor-local storage first, then common metadata; ``fallback_field`` is tried the
    same way when ``field_name`` is absent (``requirements`` list vs ``competences`` dict).
    """
    for name in (field_name, fallback_field):
        if not name:
            continue
        for source in (metadata.get(vendor.value, {}), metadata.get("common", {})):
            value = source.get(name) if isinstance(source, dict) else None
            if isinstance(value, list) and any(str(v).strip() for v in value):
                return [str(v).strip() for v in value if str(v).strip()]
            if isinstance(value, dict) and any(str(k).strip() for k in value.keys()):
                return [str(k).strip() for k in value.keys() if str(k).strip()]
    return []


def get_metadata_field(metadata: dict, vendor: ModelVendor, field: str, default: str = ""):
    """Get a metadata field, checking vendor-specific storage first, then common metadata.
    
    This implements the lookup pattern: vendor-local -> common metadata.
    Writing is always vendor-local, reading checks vendor-local first.
    
    Args:
        metadata: The metadata dict (from session.metadata or common_data["metadata"])
        vendor: The vendor to get metadata for
        field: The field name to look up (e.g., "company_name", "job_title")
        default: Default value if field is not found
    
    Returns:
        The field value from vendor-specific metadata, or common metadata, or default
    """
    # First check vendor-specific metadata (if it exists)
    vendor_metadata = metadata.get(vendor.value, {})
    if field in vendor_metadata:
        return vendor_metadata.get(field, default)
    
    # Fall back to common metadata
    common_metadata = metadata.get("common", {})
    return common_metadata.get(field, default)


def get_effective_additional_user_info(
    metadata: dict,
    vendor: ModelVendor,
    user_id: Optional[str],
) -> str:
    """Session ``additional_user_info`` plus profile ``agent_feedback_context`` (feedback Q&A for models)."""
    base = get_metadata_field(metadata, vendor, "additional_user_info", "")
    if not user_id or str(user_id).strip() in ("", "anonymous"):
        return base
    try:
        user_data = get_user_data(user_id, use_cache=True) or {}
    except Exception:
        logger.warning("get_effective_additional_user_info: failed to load user profile", exc_info=True)
        return base
    appendix = format_agent_feedback_context_for_prompt(get_agent_feedback_context(user_data))
    if not (appendix or "").strip():
        return base
    if not (base or "").strip():
        return appendix
    return (
        (base or "").rstrip()
        + "\n\n---\n\nSaved notes for model context (from feedback):\n\n"
        + appendix
    )


def language_prefix_for_session(
    metadata: dict,
    vendor: ModelVendor,
    user_id: Optional[str],
) -> str:
    """CEFR level + language-specific instructions for the job posting language."""
    if not user_id or str(user_id).strip() in ("", "anonymous"):
        return ""
    try:
        user_data = get_user_data(user_id, use_cache=False) or {}
    except Exception:
        logger.warning("language_prefix_for_session: failed to load user profile", exc_info=True)
        return ""
    lang = get_metadata_field(metadata, vendor, "language", "")
    if not (lang or "").strip():
        # Fall back to common metadata when vendor-local language is unset.
        lang = str((metadata.get("common") or {}).get("language") or "")
    return build_language_system_prefix(user_data, lang)


def set_metadata_field(metadata: dict, vendor: ModelVendor, field: str, value: str):
    """Set a metadata field in vendor-specific storage.
    
    Writing is always vendor-local - vendors never write to common metadata.
    
    Args:
        metadata: The metadata dict (from session.metadata)
        vendor: The vendor to set metadata for
        field: The field name to set (e.g., "company_name", "job_title")
        value: The value to set
    """
    # Ensure vendor-specific metadata dict exists
    if vendor.value not in metadata:
        metadata[vendor.value] = {}
    
    # Write to vendor-specific storage
    metadata[vendor.value][field] = value


def _update_cost(
    state: VendorPhaseState,
    client,
    phase: str = "unknown",
    *,
    user_id: Optional[str] = None,
    vendor_str: Optional[str] = None,
) -> None:
    """Update state with cost from client, tracking by phase.
    If user_id and vendor_str are provided, also records cost via track_api_cost for Redis/BigQuery.

    Args:
        state: The vendor phase state to update
        client: The AI client with cost/token counters
        phase: The phase name (background, draft, feedback, refine)
        user_id: Optional user id for cost tracking (when set, cost is sent to cost_tracker)
        vendor_str: Optional vendor name for cost tracking (e.g. vendor.value)
    """
    cost = float(getattr(client, "total_cost", 0.0) or 0.0)
    input_tokens = int(getattr(client, "total_input_tokens", 0) or 0)
    output_tokens = int(getattr(client, "total_output_tokens", 0) or 0)
    cached_tokens = int(getattr(client, "total_cached_tokens", 0) or 0)
    search_queries = int(getattr(client, "total_search_queries", 0) or 0)

    logger.debug(
        "_update_cost(%s): cost=%s, in=%s, out=%s, cached=%s, search=%s",
        phase,
        cost,
        input_tokens,
        output_tokens,
        cached_tokens,
        search_queries,
    )

    state.add_phase_cost(phase, cost, input_tokens, output_tokens, search_queries)
    if cost > 0 and user_id and vendor_str:
        track_api_cost(
            user_id, phase, vendor_str, cost,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            search_queries=search_queries if search_queries else None,
            cached_tokens=cached_tokens if cached_tokens else None,
        )


def _get_client_usage(client) -> tuple:
    """Get current usage from client (cost, input_tokens, output_tokens)."""
    return (
        float(getattr(client, "total_cost", 0.0) or 0.0),
        int(getattr(client, "total_input_tokens", 0) or 0),
        int(getattr(client, "total_output_tokens", 0) or 0),
    )


def _reset_client_counters(client) -> None:
    """Reset client counters after capturing usage."""
    client.total_cost = 0.0
    client.total_input_tokens = 0
    client.total_output_tokens = 0
    if hasattr(client, "total_cached_tokens"):
        client.total_cached_tokens = 0
    if hasattr(client, "total_search_queries"):
        client.total_search_queries = 0


def _create_session(
    *,
    job_text: str,
    cv_text: str,
    vendors: List[ModelVendor],
    session_id: str | None = None,
    metadata: Optional[Dict[str, Dict[str, str]]] = None,
) -> SessionState:
    session = SessionState(
        session_id=session_id or str(uuid4()),
        job_text=job_text,
        cv_text=cv_text,
        search_result=[],
        metadata=metadata or {},
        vendors_list=vendors,  # Keep for backward compatibility during migration
    )
    save_session(session)
    return session


@traceable(run_type="chain", name="run_background_phase")
def _run_background_phase(
    session_id: str,
    vendor: ModelVendor,
    common_data: dict,
    *,
    user_id: Optional[str] = None,
) -> VendorPhaseState:
    """Run the background phase for a single vendor.
    
    Reads common data, processes vendor-specific work, and saves only vendor data.
    Completely lock-free - vendors work in parallel.
    """
    _bind_user_model_overrides(user_id)
    logger.info("[PHASE] background -> start (vendor=%s)", vendor.value)
    
    # Extract common data
    job_text = common_data["job_text"]
    cv_text = common_data["cv_text"]
    metadata = common_data["metadata"]
    search_result = common_data.get("search_result", [])
    
    # Fail fast: validate critical data before doing any work
    from .job_extraction import MissingCVError
    if cv_text is None or not cv_text or not str(cv_text).strip():
        error_msg = f"CV text is missing or empty in session {session_id} - cannot proceed with background phase"
        logger.error(error_msg, extra={"session_id": session_id, "vendor": vendor.value, "cv_text": cv_text, "cv_text_type": type(cv_text).__name__})
        raise MissingCVError(error_msg)
    
    # Extract point of contact from metadata (common or vendor-local)
    point_of_contact = None
    common_metadata = metadata.get("common", {})
    if "point_of_contact" in common_metadata and common_metadata["point_of_contact"]:
        point_of_contact = common_metadata["point_of_contact"]
    elif vendor.value in metadata and "point_of_contact" in metadata[vendor.value]:
        point_of_contact = metadata[vendor.value]["point_of_contact"]
    
    # Get search results if not already cached (read-only, don't save)
    if not search_result:
        # Firestore collection connection
        collection = get_collection()
        openai_client = OpenAI()
        search_result = retrieve_similar_job_offers(job_text, collection, openai_client)
        # Note: search_result is not saved here - it should be saved by the "start phases" API call
    
    # Process vendor-specific work
    # Read metadata: check vendor-local first, then common
    # Note: it is allowed to be empty now! In case we know the intermediary but not the real one.
    company_name = get_metadata_field(metadata, vendor, "company_name", "")
    
    # Debug: log metadata and company_name
    logger.info(f"_run_background_phase: vendor={vendor.value}")
    logger.info(f"_run_background_phase: metadata keys: {list(metadata.keys())}")
    logger.info(f"_run_background_phase: metadata['common']: {metadata.get('common', {})}")
    logger.info(f"_run_background_phase: company_name from get_metadata_field: '{company_name}'")
    
    # Get additional company info from metadata (user's extra context about the company)
    additional_company_info = get_metadata_field(metadata, vendor, "additional_company_info", "")
    
    # Get search instructions from session, user profile, or default file
    user_data = None
    if user_id:
        from .firestore_store import get_user_data

        user_data = get_user_data(user_id, use_cache=True)
    search_instructions = resolve_search_instructions(
        common_data.get("search_instructions", ""),
        user_data or {},
    )

    trace_dir = Path("trace", f"{company_name}.{vendor.value}.background")
    trace_dir.mkdir(parents=True, exist_ok=True)
    ai_client = get_client(vendor)
    logger.info("[PHASE] background -> %s :: select_top_documents", vendor.value)
    result = select_top_documents(search_result, job_text, ai_client, trace_dir)
    top_docs = result["top_docs"]
    logger.info("[PHASE] background -> %s :: company_research", vendor.value)
    company_report = company_research(company_name, job_text, ai_client, trace_dir, point_of_contact=point_of_contact, additional_company_info=additional_company_info, search_instructions=search_instructions)

    state = VendorPhaseState(
        top_docs=top_docs,
        company_report=company_report,
    )
    _update_cost(state, ai_client, phase="background", user_id=user_id, vendor_str=vendor.value)
    
    # Save vendor-specific data (lock-free, atomic)
    from .session_store import save_vendor_data
    save_vendor_data(session_id, vendor.value, state)
    
    return state


@traceable(run_type="chain", name="advance_to_plan")
def advance_to_plan(
    *,
    session_id: str,
    vendor: ModelVendor,
    company_report_override: Optional[str] = None,
    structure_instructions: str = "",
    user_id: Optional[str] = None,
) -> VendorPhaseState:
    """Generate an approved-waiting strategic letter plan (CV, job, research, structure instructions)."""
    _bind_user_model_overrides(user_id)
    from .session_store import load_session

    try:
        session = load_session(session_id, force_reload=True)
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"Failed to load session {session_id}: {e}") from e

    if session is None:
        raise ValueError(f"Session {session_id} not found in database")

    state = session.vendors.get(vendor.value)
    if state is None:
        has_metadata = (vendor.value in session.metadata and session.metadata[vendor.value]) or "common" in session.metadata
        if has_metadata:
            company_name = get_metadata_field(session.metadata, vendor, "company_name", "Unknown Company")
            state = VendorPhaseState()
            state.company_report = company_report_override or ""
            session_pick = _session_selected_top_docs(session)
            if session_pick:
                state.top_docs = session_pick
            elif hasattr(session, "search_result") and session.search_result:
                trace_dir_bg = Path("trace", f"{company_name}.{vendor.value}.background")
                trace_dir_bg.mkdir(parents=True, exist_ok=True)
                ai_client_bg = get_client(vendor)
                try:
                    state.top_docs = select_top_documents(session.search_result, session.job_text, ai_client_bg, trace_dir_bg)["top_docs"]
                    _update_cost(state, ai_client_bg, phase="background", user_id=user_id, vendor_str=vendor.value)
                except Exception:
                    state.top_docs = []
            else:
                state.top_docs = []
            session.vendors[vendor.value] = state
            if vendor not in session.vendors_list:
                session.vendors_list.append(vendor)
            from .session_store import save_vendor_data, save_session

            save_vendor_data(session.session_id, vendor.value, state)
            save_session(session)
        else:
            raise ValueError(f"Vendor {vendor.value} not in session")

    company_name = get_metadata_field(session.metadata, vendor, "company_name", "Unknown Company")
    trace_dir = Path("trace", f"{company_name}.{vendor.value}.plan")
    trace_dir.mkdir(parents=True, exist_ok=True)
    ai_client = get_client(vendor)

    top_docs = _resolve_top_docs_for_phases(session, state)
    company_report = company_report_override or state.company_report or ""
    job_text = session.job_text
    cv_text = session.cv_text

    si = (structure_instructions or "").strip() or (session.structure_instructions or "").strip()
    if not si:
        si = get_structure_instructions()

    additional_user_info = get_effective_additional_user_info(session.metadata, vendor, user_id)

    state.company_report = company_report
    state.top_docs = top_docs

    try:
        _reset_client_counters(ai_client)
        logger.info("[PHASE] plan -> %s :: generate_letter_plan (LETTER_PLAN)", vendor.value)
        hire_problem = str(get_metadata_field(session.metadata, vendor, "hire_problem", "") or "")
        language_prefix = language_prefix_for_session(session.metadata, vendor, user_id)
        letter_plan = generate_letter_plan(
            cv_text,
            top_docs,
            company_report,
            job_text,
            ai_client,
            trace_dir,
            structure_instructions=si,
            additional_user_info=additional_user_info,
            hire_problem=hire_problem,
            language_prefix=language_prefix,
            model_role=_phase_model_role_for_call(vendor, "letter_plan", user_id),
        )
        _update_cost(state, ai_client, phase="plan", user_id=user_id, vendor_str=vendor.value)
        _reset_client_counters(ai_client)
    except Exception:
        logger.exception("advance_to_plan failed for vendor=%s session_id=%s", vendor.value, session.session_id)
        raise

    state.letter_plan = letter_plan
    session.vendors[vendor.value] = state
    from .session_store import save_vendor_data

    save_vendor_data(session.session_id, vendor.value, state)
    return state


@traceable(run_type="chain", name="advance_to_draft")
def advance_to_draft(
    *,
    session_id: str,
    vendor: ModelVendor,
    company_report_override: Optional[str] = None,
    style_instructions: str = "",
    letter_plan_override: Optional[str] = None,
    user_id: Optional[str] = None,
    run_checks: bool = True,
) -> VendorPhaseState:
    """Draft the letter, then (unless ``run_checks`` is False) run the feedback checks and their
    review on it. The opportunity batch skips the checks when nobody will read them."""
    _bind_user_model_overrides(user_id)
    # Force reload from MongoDB to ensure we have the latest session state
    # This is important because the session might have been updated by background phase
    from .session_store import load_session
    try:
        session = load_session(session_id, force_reload=True)
    except ValueError as e:
        # Re-raise deserialization errors as-is (they're already descriptive)
        raise
    except Exception as e:
        # Wrap other errors
        raise ValueError(f"Failed to load session {session_id}: {e}") from e
    
    if session is None:
        raise ValueError(f"Session {session_id} not found in database")
    
    # Debug: print session state to help diagnose issues
    logger.debug("advance_to_draft: session_id=%s, vendor=%s", session_id, vendor.value)
    logger.debug("session.vendors keys: %s", list(session.vendors.keys()))
    logger.debug("session.vendors_list: %s", [v.value for v in session.vendors_list])
    logger.debug("session.metadata keys: %s", list(session.metadata.keys()))

    state = session.vendors.get(vendor.value)
    if state is None:
        # Vendor might not be in session if background phase failed
        # But if we have metadata (vendor-local or common), recreate the state as if API had succeeded with user's input
        # Check if we have any metadata (vendor-local or common)
        has_metadata = (vendor.value in session.metadata and session.metadata[vendor.value]) or "common" in session.metadata
        if has_metadata:
            # Recreate state exactly as if API had succeeded but returned user's manual input
            # Example letters: session selected_top_docs (job intake), else rerank from search_result.
            company_name = get_metadata_field(session.metadata, vendor, "company_name", "Unknown Company")
            
            state = VendorPhaseState()
            state.company_report = company_report_override or ""

            session_pick = _session_selected_top_docs(session)
            if session_pick:
                state.top_docs = session_pick
            elif hasattr(session, 'search_result') and session.search_result:
                # Run retrieval to get top_docs (same as background when no intake selection)
                trace_dir = Path("trace", f"{company_name}.{vendor.value}.background")
                trace_dir.mkdir(parents=True, exist_ok=True)
                ai_client = get_client(vendor)
                try:
                    state.top_docs = select_top_documents(session.search_result, session.job_text, ai_client, trace_dir)["top_docs"]
                    _update_cost(state, ai_client, phase="background", user_id=user_id, vendor_str=vendor.value)
                except Exception:
                    # If retrieval fails, use empty list (user can proceed with just company_report)
                    state.top_docs = []
                    state.cost = 0.0
            else:
                # No search_result available, use empty list
                state.top_docs = []
                state.cost = 0.0
            
            session.vendors[vendor.value] = state
            # Keep vendors_list in sync for backward compatibility
            if vendor not in session.vendors_list:
                session.vendors_list.append(vendor)
            # Save vendor state to session_vendors collection
            from .session_store import save_vendor_data
            save_vendor_data(session.session_id, vendor.value, state)
            # Save common session data (vendors_list update)
            save_session(session)
        else:
            raise ValueError(f"Vendor {vendor.value} not in session")

    # Get company_name: check vendor-local first, then common
    company_name = get_metadata_field(session.metadata, vendor, "company_name", "Unknown Company")
    trace_dir = Path("trace", f"{company_name}.{vendor.value}.draft")
    trace_dir.mkdir(parents=True, exist_ok=True)
    ai_client = get_client(vendor)

    inputs = resolve_draft_inputs(
        session,
        state,
        vendor,
        user_id,
        company_report_override=company_report_override,
        style_instructions=style_instructions,
    )
    top_docs = inputs.top_docs
    company_report = inputs.company_report
    job_text = inputs.job_text
    cv_text = inputs.cv_text
    style_instructions = inputs.style_instructions

    letter_plan = (
        letter_plan_override
        if letter_plan_override is not None
        else (state.letter_plan or "")
    )
    letter_plan = (letter_plan or "").strip()
    state.letter_plan = letter_plan
    if letter_plan:
        logger.info("[PHASE] draft -> %s :: using approved letter plan", vendor.value)
    else:
        logger.info("[PHASE] draft -> %s :: no letter plan (optional plan step skipped)", vendor.value)

    additional_user_info = inputs.additional_user_info
    hire_problem = inputs.hire_problem
    language_prefix = inputs.language_prefix

    state.company_report = company_report
    state.top_docs = top_docs

    try:
        # Reset counters to track draft generation separately
        _reset_client_counters(ai_client)
        
        logger.info("[PHASE] draft -> %s :: generate_letter (LETTER_DRAFT)", vendor.value)
        draft_letter, known_weaknesses = generate_letter(
            cv_text,
            top_docs,
            company_report,
            job_text,
            ai_client,
            trace_dir,
            style_instructions,
            additional_user_info,
            letter_plan=letter_plan,
            hire_problem=hire_problem,
            language_prefix=language_prefix,
            model_role=_phase_model_role_for_call(vendor, "letter_draft", user_id),
        )
        state.known_weaknesses = known_weaknesses
        
        # Capture draft cost before feedback generation
        _update_cost(state, ai_client, phase="draft", user_id=user_id, vendor_str=vendor.value)
        _reset_client_counters(ai_client)

        if run_checks:
            # Run checks on the draft so the user can review/override feedback before refinement
            state = _check_and_review(session, state, vendor, ai_client, inputs, draft_letter, known_weaknesses, user_id)
            feedback = state.feedback
        else:
            feedback = {}

    except Exception:
        logger.exception("advance_to_draft failed for vendor=%s session_id=%s", vendor.value, session.session_id)
        raise

    state.draft_letter = draft_letter
    state.known_weaknesses = known_weaknesses
    state.feedback = feedback
    
    # Save vendor-specific data to session_vendors collection (lock-free)
    from .session_store import save_vendor_data
    for v_name, v_state in session.vendors.items():
        save_vendor_data(session.session_id, v_name, v_state)
    
    return state


def _check_and_review(
    session: SessionState,
    state: VendorPhaseState,
    vendor: ModelVendor,
    ai_client: Any,
    inputs: DraftInputs,
    letter: str,
    known_weaknesses: Any,
    user_id: Optional[str],
) -> VendorPhaseState:
    """The feedback half of the draft phase on ``letter``: the checks, their review, and input
    questions linked across the session's vendors. Costs are recorded per phase; returns the state."""
    logger.info("[PHASE] draft -> %s :: running checks (FEEDBACK)", vendor.value)
    feedback = run_phased_feedback_checks(
        draft_letter=letter,
        cv_text=inputs.cv_text,
        company_report=inputs.company_report,
        job_text=inputs.job_text,
        top_docs=inputs.top_docs,
        client=ai_client,
        style_instructions=inputs.style_instructions,
        additional_user_info=inputs.additional_user_info,
        hire_problem=inputs.hire_problem,
        known_weaknesses=known_weaknesses,
    )

    # Capture feedback cost separately
    _update_cost(state, ai_client, phase="feedback", user_id=user_id, vendor_str=vendor.value)
    _reset_client_counters(ai_client)

    feedback = review_feedback_for_vendor(
        client=ai_client,
        draft_letter=letter,
        feedback=feedback,
        style_instructions=inputs.style_instructions,
        cv_text=inputs.cv_text,
        additional_user_info=inputs.additional_user_info,
        company_report=inputs.company_report,
        job_text=inputs.job_text,
        top_docs=inputs.top_docs,
        vendor=vendor.value,
        hire_problem=inputs.hire_problem,
        known_weaknesses=known_weaknesses,
    )
    state.feedback = feedback
    session.vendors[vendor.value] = state
    merge_input_clusters_across_session_vendors(session=session, client=ai_client)
    state = session.vendors[vendor.value]

    _update_cost(state, ai_client, phase=FEEDBACK_REVIEW_PHASE, user_id=user_id, vendor_str=vendor.value)
    return state


def check_letter(
    *,
    session_id: str,
    vendor: ModelVendor,
    letter: str,
    style_instructions: str = "",
    user_id: Optional[str] = None,
) -> VendorPhaseState:
    """Run the draft phase's checks and review on ``letter`` (a rewrite to comment again) and
    store them as the vendor's feedback. The letter texts themselves are left as they are."""
    _bind_user_model_overrides(user_id)
    from .session_store import load_session, save_vendor_data

    session = load_session(session_id, force_reload=True)
    if session is None:
        raise ValueError(f"Session {session_id} not found in database")
    state = session.vendors.get(vendor.value)
    if state is None:
        raise ValueError(f"Vendor {vendor.value} not in session")
    if not (letter or "").strip():
        raise ValueError("No letter to check")
    ai_client = get_client(vendor)
    inputs = resolve_draft_inputs(session, state, vendor, user_id, style_instructions=style_instructions)
    _reset_client_counters(ai_client)
    state = _check_and_review(session, state, vendor, ai_client, inputs, letter, state.known_weaknesses, user_id)
    for v_name, v_state in session.vendors.items():
        save_vendor_data(session.session_id, v_name, v_state)
    return state


@traceable(run_type="chain", name="advance_to_refinement")
def advance_to_refinement(
    *,
    session_id: str,
    vendor: ModelVendor,
    draft_override: Optional[str] = None,
    feedback_override: Optional[Dict[str, Any]] = None,
    company_report_override: Optional[str] = None,
    fancy: bool = False,
    letter_plan_override: Optional[str] = None,
    style_instructions: str = "",
    user_id: Optional[str] = None,
) -> VendorPhaseState:
    _bind_user_model_overrides(user_id)
    # Force reload from MongoDB to ensure we have the latest session state
    from .session_store import load_session
    try:
        session = load_session(session_id, force_reload=True)
    except ValueError as e:
        # Re-raise deserialization errors as-is (they're already descriptive)
        raise
    except Exception as e:
        # Wrap other errors
        raise ValueError(f"Failed to load session {session_id}: {e}") from e
    
    if session is None:
        raise ValueError(f"Session {session_id} not found in database")

    state = session.vendors.get(vendor.value)
    if state is None:
        raise ValueError(f"Vendor {vendor.value} not in session")

    # Get company_name: check vendor-local first, then common
    company_name = get_metadata_field(session.metadata, vendor, "company_name", "Unknown Company")
    trace_dir = Path("trace", f"{company_name}.{vendor.value}.refine")
    trace_dir.mkdir(parents=True, exist_ok=True)
    ai_client = get_client(vendor)

    top_docs = _resolve_top_docs_for_phases(session, state)
    company_report = company_report_override or state.company_report or ""
    draft_letter = draft_override or state.draft_letter or ""
    if not draft_letter:
        logger.error("Missing draft letter for refinement (session_id=%s, vendor=%s)", session_id, vendor.value)
        raise ValueError("Missing draft letter for refinement")

    state.company_report = company_report
    state.top_docs = top_docs
    if feedback_override is not None:
        merged = dict(state.feedback or {})
        merged.update(feedback_override)
        state.feedback = merged

    letter_plan_raw = letter_plan_override if letter_plan_override is not None else (state.letter_plan or "")
    letter_plan = (letter_plan_raw or "").strip()
    if letter_plan_override is not None:
        state.letter_plan = letter_plan

    try:
        feedback = normalize_feedback_map(state.feedback, top_docs=top_docs)
        logger.info("[PHASE] refine -> %s :: rewrite_letter (LETTER_REFINE)", vendor.value)
        si = (style_instructions or "").strip()
        if not si:
            si = session.style_instructions or ""
        refined = rewrite_letter(
            draft_letter,
            feedback.get("instruction", []),
            feedback.get("accuracy", []),
            feedback.get("precision", []),
            feedback.get("company_fit", []),
            feedback.get("goal_fit", []),
            feedback.get("user_fit", []),
            feedback.get("human", []),
            ai_client,
            trace_dir,
            letter_plan=letter_plan,
            style_instructions=si,
            language_prefix=language_prefix_for_session(session.metadata, vendor, user_id),
            model_role=_phase_model_role_for_call(vendor, "letter_refine", user_id),
        )

        if fancy:
            logger.info("[PHASE] refine -> %s :: fancy_letter", vendor.value)
            refined = fancy_letter(refined, ai_client)
    except Exception:
        logger.exception("advance_to_refinement failed for vendor=%s session_id=%s", vendor.value, session.session_id)
        raise

    state.draft_letter = draft_letter
    state.final_letter = refined
    state.feedback = {k: feedback[k] for k in ("instruction", "accuracy", "precision", "company_fit", "goal_fit", "user_fit", "human")}
    _update_cost(state, ai_client, phase="refine", user_id=user_id, vendor_str=vendor.value)
    
    # Save vendor-specific data to session_vendors collection (lock-free)
    from .session_store import save_vendor_data
    save_vendor_data(session.session_id, vendor.value, state)
    
    return state


def get_session(session_id: str) -> Optional[SessionState]:
    """Get a session by ID. Loads from MongoDB if not in cache."""
    return get_session_from_store(session_id)

