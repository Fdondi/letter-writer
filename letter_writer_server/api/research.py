from fastapi import APIRouter, HTTPException, Depends, Request
from typing import List, Optional
from pydantic import BaseModel

from pathlib import Path
from letter_writer.client import get_extraction_client
from letter_writer.generation import extract_job_metadata_no_requirements, resolve_search_instructions
from letter_writer.research import perform_company_research, perform_poc_research
from letter_writer.firestore_store import get_user_data
from letter_writer_server.core.session import Session, get_session, require_auth
from letter_writer_server.api.cost_utils import check_spending_limits
from letter_writer_server.api.misc import _reset_client_counters, _track_and_reset_client_cost

router = APIRouter()

class ExtractCompanyMetadataRequest(BaseModel):
    job_text: str


class ResearchCompanyRequest(BaseModel):
    company_name: str
    job_text: Optional[str] = ""
    models: Optional[List[str]] = None
    additional_company_info: Optional[str] = ""


class ResearchPocRequest(BaseModel):
    poc_name: str
    company_name: str
    job_text: Optional[str] = ""
    models: Optional[List[str]] = None


@router.post("/company/extract/", dependencies=[Depends(require_auth)])
def extract_company_metadata(data: ExtractCompanyMetadataRequest, session: Session = Depends(get_session), _limit: None = Depends(check_spending_limits)):
    """Part 3: Extract company metadata from job text (stateless, no user context)."""
    try:
        user_id = (session.get("user") or {}).get("id") or "anonymous"
        user_data = get_user_data(user_id, use_cache=True) if user_id and user_id != "anonymous" else {}
        extract_vendor, ai_client = get_extraction_client(user_data)
        _reset_client_counters(ai_client)
        trace_dir = Path("trace", "research.company.extraction")
        try:
            extraction = extract_job_metadata_no_requirements(data.job_text, ai_client, trace_dir=trace_dir)
        finally:
            _track_and_reset_client_cost(user_id=user_id, phase="extract", vendor=extract_vendor.value, client=ai_client)
        return {"status": "ok", "extraction": extraction}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Company extraction failed: {e}")


@router.post("/company/", dependencies=[Depends(require_auth)])
def research_company(data: ResearchCompanyRequest, session: Session = Depends(get_session), _limit: None = Depends(check_spending_limits)):
    """Part 4: Company background research (cache → vector search → new). Stateless."""
    models = data.models or ["openai"]
    company_name = (data.company_name or "").strip()

    if not company_name:
        raise HTTPException(status_code=400, detail="company_name is required")

    try:
        user_data = None
        user = session.get("user")
        if user:
            user_data = get_user_data(user["id"], use_cache=True)
        search_instructions = resolve_search_instructions(
            session.get("search_instructions", ""),
            user_data or {},
        )
        result = perform_company_research(
            company_name=company_name,
            models=models,
            job_text=data.job_text or "",
            additional_company_info=data.additional_company_info or "",
            search_instructions=search_instructions,
            user_data=user_data,
        )
        return {
            "status": "ok",
            "company_name": company_name,
            "results": result["results"],
            "source": result["source"],
            "resolved_name": result.get("resolved_name", company_name),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/poc/", dependencies=[Depends(require_auth)])
def research_poc(data: ResearchPocRequest, session: Session = Depends(get_session), _limit: None = Depends(check_spending_limits)):
    models = data.models or ["openai"]
    try:
        user = session.get("user")
        user_data = get_user_data(user["id"], use_cache=True) if user else {}
        results = perform_poc_research(
            poc_name=data.poc_name,
            models=models,
            company_name=data.company_name,
            job_text=data.job_text,
            user_data=user_data,
        )
        return {"status": "ok", "results": results}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
