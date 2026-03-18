"""
Module 1: Resume Optimizer API Endpoints
- POST /optimize — LLM-powered keyword gap analysis + ATS score
- POST /generate — generate tailored LaTeX resume + compile PDF
- GET /download/{filename} — serve generated files
"""
import logging
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from backend.config import MAIN_CV_PATH, UPDATED_DIR
from backend.models import (
    OptimizeRequest, OptimizeResponse, KeywordResult,
    GenerateRequest, GenerateResponse,
)
from backend.services.nlp import extract_keywords
from backend.services.llm import extract_keywords_with_llm
from backend.services.latex import generate_tailored_resume, read_master_cv

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/optimize", response_model=OptimizeResponse)
async def optimize_resume(req: OptimizeRequest):
    """
    Analyze JD against CV.
    Step 1: Fast NLP extraction to get raw keyword candidates
    Step 2: LLM filters noise and returns only genuinely useful keywords
    """
    cv_text = req.cv_text if req.cv_text else read_master_cv()

    # Step 1: Raw NLP extraction (fast, free, noisy)
    nlp_result = extract_keywords(req.jd_text, cv_text)
    raw_keywords = nlp_result["jd_keywords"]

    # Step 2: LLM filters the noise → high-quality keywords only
    llm_result = await extract_keywords_with_llm(req.jd_text, cv_text, raw_keywords)

    if llm_result:
        # LLM succeeded — use its output
        matched = llm_result["keywords_already_present"]
        missing_applicable = llm_result["keywords_to_add"]
        ats_before = llm_result["ats_score_before"]
        ats_after = llm_result["ats_score_after"]
        reasoning = llm_result["reasoning"]

        keyword_details = []
        for kw in matched:
            keyword_details.append(KeywordResult(keyword=kw, category="matched", importance=0.8))
        for kw in missing_applicable:
            keyword_details.append(KeywordResult(keyword=kw, category="missing_applicable", importance=0.9))

        logger.info(f"LLM keyword extraction: {len(matched)} matched, {len(missing_applicable)} to add. {reasoning}")

        return OptimizeResponse(
            ats_score_before=ats_before,
            ats_score_after=ats_after,
            matched=matched,
            missing_applicable=missing_applicable,
            missing_stretch=[],  # LLM already filtered these out
            total_jd_keywords=len(matched) + len(missing_applicable),
            keyword_details=keyword_details,
        )
    else:
        # LLM failed — fall back to NLP result (better than nothing)
        logger.warning("LLM keyword extraction failed, falling back to NLP")
        return OptimizeResponse(
            ats_score_before=nlp_result["ats_score_before"],
            ats_score_after=nlp_result["ats_score_after"],
            matched=nlp_result["matched"],
            missing_applicable=nlp_result["missing_applicable"],
            missing_stretch=nlp_result["missing_stretch"],
            total_jd_keywords=nlp_result["total_jd_keywords"],
            keyword_details=[KeywordResult(**kd) for kd in nlp_result["keyword_details"]],
        )


@router.post("/generate", response_model=GenerateResponse)
async def generate_resume(req: GenerateRequest):
    """Generate a tailored LaTeX resume via single LLM call + compile PDF."""
    if not req.missing_keywords:
        raise HTTPException(400, "No missing keywords provided. Run /optimize first.")

    cv_text = req.cv_text if req.cv_text else None

    result = await generate_tailored_resume(
        jd_text=req.jd_text,
        missing_keywords=req.missing_keywords,
        cv_text=cv_text,
    )

    return GenerateResponse(
        latex_source=result["latex_source"],
        pdf_available=result["pdf_available"],
        pdf_filename=result.get("pdf_filename"),
        tex_filename=result.get("tex_filename"),
        changes_made=result["changes_made"],
        compilation_error=result.get("compilation_error"),
    )


@router.get("/download/{filename}")
async def download_file(filename: str):
    """Download a generated resume file (tex or pdf)."""
    if ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(400, "Invalid filename")

    file_path = UPDATED_DIR / filename
    if not file_path.exists():
        raise HTTPException(404, f"File not found: {filename}")

    media_type = "application/pdf" if filename.endswith(".pdf") else "text/plain"
    return FileResponse(str(file_path), filename=filename, media_type=media_type)


@router.get("/master-cv")
async def get_master_cv():
    """Return the master CV text (for display in frontend)."""
    return {"cv_text": read_master_cv()}
