"""
LaTeX Resume Generation Service — v2

Single LLM call generates the complete modified .tex file.
Multi-compiler fallback chain for PDF compilation.
Progressive one-page enforcement.
Dynamic validation (extracts critical strings from CV automatically).
"""
import re
import os
import subprocess
import shutil
import logging
import hashlib
from pathlib import Path
from typing import Optional

from backend.config import MAIN_CV_PATH, UPDATED_DIR, ALLOW_REMOTE_COMPILATION
from backend.services.llm import generate_latex_with_llm

logger = logging.getLogger(__name__)


def read_master_cv() -> str:
    """Read the master CV LaTeX source."""
    return MAIN_CV_PATH.read_text(encoding="utf-8")


# ============================================================
# Dynamic Critical String Extraction
# ============================================================

def _extract_critical_strings(latex: str) -> list[str]:
    """
    Dynamically extract critical strings from a LaTeX CV that must be preserved.
    Returns person name, company names, institution names.
    """
    critical = []

    # Extract person name from \scshape or \Huge
    name_match = re.search(r'\\(?:Huge|LARGE|Large)\s*(?:\\scshape\s*)?([A-Z][a-z]+ [A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)', latex)
    if name_match:
        critical.append(name_match.group(1).strip())

    # Extract company/institution names from \resumeSubheading first argument
    for match in re.finditer(r'\\resumeSubheading\s*\{([^}]+)\}', latex):
        name = match.group(1).strip()
        # Clean LaTeX formatting
        name = re.sub(r'\\[a-zA-Z]+\{?', '', name)
        name = re.sub(r'[{}]', '', name).strip()
        if name and len(name) > 2:
            critical.append(name)

    # Extract institution names from education table
    for match in re.finditer(r'(?:National Institute|NIT|IIT|IIM|BITS|University|College)[^\\&\n]+', latex):
        name = match.group(0).strip().rstrip(',')
        if name:
            critical.append(name)

    return list(set(critical))  # deduplicate


# ============================================================
# Validation
# ============================================================

def _validate_latex(original: str, generated: str) -> list[str]:
    """
    Validate that LLM-generated LaTeX preserves critical structure.
    Extracts critical strings dynamically from the original CV.
    Returns list of error messages (empty = valid).
    """
    errors = []

    if not generated.strip():
        return ["Generated LaTeX is empty"]

    # Must start with \documentclass and end with \end{document}
    if r"\documentclass" not in generated[:200]:
        errors.append("Missing \\documentclass")
    if r"\end{document}" not in generated[-100:]:
        errors.append("Missing \\end{document}")

    # Check brace balance
    opens = generated.count("{")
    closes = generated.count("}")
    if abs(opens - closes) > 2:
        errors.append(f"Brace imbalance: {opens} open vs {closes} close")

    # Check required sections exist
    required_sections = ["Education", "Experience", "Technical Skills"]
    for section in required_sections:
        if f"\\section{{{section}}}" not in generated:
            errors.append(f"Missing section: {section}")

    # Check \resumeSubheading count matches (companies should not be added/removed)
    orig_count = original.count(r"\resumeSubheading")
    gen_count = generated.count(r"\resumeSubheading")
    if gen_count < orig_count:
        errors.append(f"Lost \\resumeSubheading entries: {orig_count} -> {gen_count}")

    # Dynamic critical content check
    critical_strings = _extract_critical_strings(original)
    for s in critical_strings:
        if s not in generated:
            errors.append(f"Missing critical content: {s}")

    # Check for common LLM LaTeX errors
    # Double-escaped backslashes (\\textbf instead of \textbf)
    if "\\\\textbf" in generated and "\\\\textbf" not in original:
        errors.append("Double-escaped backslashes detected (\\\\textbf)")

    # Check for broken \resumeItem (missing closing brace)
    resume_items = re.findall(r'\\resumeItem\{', generated)
    if len(resume_items) > 0:
        # Simple heuristic: count resumeItem opens vs the pattern of resumeItem{...}
        for i, match in enumerate(re.finditer(r'\\resumeItem\{', generated)):
            pos = match.end()
            depth = 1
            while pos < len(generated) and depth > 0:
                if generated[pos] == '{':
                    depth += 1
                elif generated[pos] == '}':
                    depth -= 1
                pos += 1
            if depth != 0:
                errors.append(f"Unclosed \\resumeItem brace (item #{i+1})")
                break

    return errors


def _safe_skill_injection(latex: str, keywords: list[str]) -> str:
    """
    Fallback: safely append keywords to Technical Skills section.
    Only does simple comma-append — no regex manipulation of bullet points.
    """
    for kw in keywords[:10]:
        # Find the last skills line before \end{itemize} in Technical Skills section
        skills_match = re.search(
            r'(\\\textbf\{Go-to-Market:?\}\{[^}]*)',
            latex
        )
        if skills_match:
            display_kw = kw.title() if len(kw) > 3 else kw.upper()
            old = skills_match.group(1)
            new = old.rstrip() + f", {display_kw}"
            latex = latex.replace(old, new, 1)
    return latex


# ============================================================
# PDF Compilation — Multi-compiler fallback chain
# ============================================================

def _find_compiler() -> Optional[tuple[str, list[str]]]:
    """
    Find the best available LaTeX compiler.
    Returns (name, command_template) or None.
    """
    # 1. pdflatex
    if shutil.which("pdflatex"):
        return ("pdflatex", ["pdflatex", "-interaction=nonstopmode", "-output-directory={outdir}", "{texfile}"])

    # 2. tectonic (single binary, auto-downloads packages)
    if shutil.which("tectonic"):
        return ("tectonic", ["tectonic", "--outdir={outdir}", "{texfile}"])

    # 3. latexmk
    if shutil.which("latexmk"):
        return ("latexmk", ["latexmk", "-pdf", "-interaction=nonstopmode", "-outdir={outdir}", "{texfile}"])

    return None


def _get_page_count(pdf_path: Path) -> Optional[int]:
    """Get page count of a PDF using pypdf."""
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path))
        return len(reader.pages)
    except ImportError:
        logger.debug("pypdf not installed — cannot check page count")
        return None
    except Exception as e:
        logger.debug(f"Failed to read PDF page count: {e}")
        return None


def _compile_local(tex_path: Path) -> dict:
    """
    Compile .tex to PDF using a local compiler.
    Returns {"success": bool, "pdf_path": Path|None, "compiler": str, "error": str|None}
    """
    compiler_info = _find_compiler()
    if not compiler_info:
        return {"success": False, "pdf_path": None, "compiler": "none", "error": "No LaTeX compiler found"}

    name, cmd_template = compiler_info
    outdir = str(tex_path.parent)
    texfile = str(tex_path)

    cmd = [part.format(outdir=outdir, texfile=texfile) for part in cmd_template]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            cwd=outdir,
        )

        pdf_path = tex_path.with_suffix(".pdf")
        if pdf_path.exists():
            return {"success": True, "pdf_path": pdf_path, "compiler": name, "error": None}

        # Extract meaningful error from log
        error_lines = [l for l in result.stdout.split("\n") if l.startswith("!") or "Error" in l]
        error_msg = "; ".join(error_lines[:3]) if error_lines else result.stderr[:300]
        return {"success": False, "pdf_path": None, "compiler": name, "error": f"{name} failed: {error_msg}"}

    except subprocess.TimeoutExpired:
        return {"success": False, "pdf_path": None, "compiler": name, "error": f"{name} timed out (60s)"}
    except Exception as e:
        return {"success": False, "pdf_path": None, "compiler": name, "error": str(e)}


def _compile_remote(tex_content: str, output_path: Path) -> dict:
    """
    Compile .tex via latexonline.cc remote API.
    Returns {"success": bool, "pdf_path": Path|None, "compiler": str, "error": str|None}
    """
    if not ALLOW_REMOTE_COMPILATION:
        return {"success": False, "pdf_path": None, "compiler": "remote_disabled",
                "error": "Remote compilation disabled. Set ALLOW_REMOTE_COMPILATION=true in .env"}

    import requests

    try:
        logger.info("Compiling via latex.ytotech.com (remote)...")

        url = "https://latex.ytotech.com/builds/sync"
        payload = {
            "compiler": "pdflatex",
            "resources": [{"main": True, "content": tex_content}],
        }
        resp = requests.post(url, json=payload, timeout=60)

        if resp.status_code in (200, 201) and resp.headers.get("content-type", "").startswith("application/pdf"):
            output_path.write_bytes(resp.content)
            return {"success": True, "pdf_path": output_path, "compiler": "latex.ytotech.com", "error": None}

        error_text = resp.text[:200] if resp.headers.get("content-type", "").startswith("text") else ""
        return {"success": False, "pdf_path": None, "compiler": "latex.ytotech.com",
                "error": f"Remote compilation returned {resp.status_code}: {error_text}".strip()}

    except Exception as e:
        return {"success": False, "pdf_path": None, "compiler": "latex.ytotech.com",
                "error": f"Remote compilation failed: {e}"}


def _compile_pdf(tex_path: Path) -> dict:
    """
    Multi-compiler fallback chain: local → remote.
    Returns {"success": bool, "pdf_path": Path|None, "compiler": str, "error": str|None, "pages": int|None}
    """
    # Try local first
    result = _compile_local(tex_path)

    # If local failed, try remote
    if not result["success"]:
        local_error = result["error"]
        tex_content = tex_path.read_text(encoding="utf-8")
        pdf_path = tex_path.with_suffix(".pdf")
        result = _compile_remote(tex_content, pdf_path)
        if not result["success"]:
            result["error"] = f"Local: {local_error}. Remote: {result['error']}"

    # Check page count if compilation succeeded
    if result["success"] and result["pdf_path"]:
        result["pages"] = _get_page_count(result["pdf_path"])
    else:
        result["pages"] = None

    return result


# ============================================================
# Progressive One-Page Enforcement
# ============================================================

SPACING_STAGES = [
    # Stage 1: Reduce section vspace by 2pt
    [
        (r"\\vspace\{-12pt\}", r"\\vspace{-14pt}"),
        (r"\\vspace\{-18PT\}", r"\\vspace{-20pt}"),
        (r"\\vspace\{-15pt\}", r"\\vspace{-17pt}"),
        (r"\\vspace\{-14pt\}", r"\\vspace{-16pt}"),
    ],
    # Stage 2: Reduce item/list spacing
    [
        (r"\\vspace\{-3pt\}", r"\\vspace{-4pt}"),
        (r"\\vspace\{-7pt\}", r"\\vspace{-8pt}"),
        (r"\\vspace\{-3\.8pt\}", r"\\vspace{-5pt}"),
        (r"\\vspace\{4pt\}", r"\\vspace{2pt}"),
        (r"\\vspace\{2pt\}", r"\\vspace{1pt}"),
    ],
    # Stage 3: Reduce font size
    [("10.5pt]{article}", "10pt]{article}")],
    # Stage 4: Tighten margins
    [
        ("left=0.9in", "left=0.8in"),
        ("right=0.9in", "right=0.8in"),
    ],
    # Stage 5: Increase top margin offset
    [
        ("top=0.9in", "top=0.7in"),
        (r"\\addtolength{\\topmargin}{-.7in}", r"\\addtolength{\\topmargin}{-.8in}"),
    ],
    # Stage 6: More aggressive margins
    [
        ("left=0.8in", "left=0.6in"),
        ("right=0.8in", "right=0.6in"),
        ("bottom=0.4in", "bottom=0.3in"),
    ],
    # Stage 7: Font 10pt -> 9.5pt and further vspace reductions
    [
        ("10pt]{article}", "9.5pt]{article}"),
        (r"\\vspace\{-14pt\}", r"\\vspace{-16pt}"),
        (r"\\vspace\{-16pt\}", r"\\vspace{-18pt}"),
        (r"\\vspace\{-17pt\}", r"\\vspace{-19pt}"),
        (r"\\vspace\{-20pt\}", r"\\vspace{-22pt}"),
    ],
]


def _force_one_page(latex: str) -> str:
    """
    Nuclear option: force one page by adding \\enlargethispage and removing
    conflicting margin adjustments. Only called if all spacing stages fail.
    """
    if r"\enlargethispage" not in latex:
        latex = latex.replace(r"\begin{document}", r"\begin{document}" + "\n" + r"\enlargethispage{2in}")

    latex = re.sub(r"\\addtolength\{\\oddsidemargin\}\{[^}]+\}\n?", "", latex)
    latex = re.sub(r"\\addtolength\{\\evensidemargin\}\{[^}]+\}\n?", "", latex)
    latex = re.sub(r"\\addtolength\{\\textwidth\}\{[^}]+\}\n?", "", latex)

    return latex


def _apply_spacing_stage(latex: str, stage: list[tuple[str, str]]) -> str:
    """Apply a single spacing reduction stage."""
    for old, new in stage:
        if old.startswith("\\\\"):  # regex pattern
            latex = re.sub(old, new, latex, flags=re.IGNORECASE)
        else:  # literal string replacement
            latex = latex.replace(old, new)
    return latex


def _enforce_one_page(latex: str, tex_path: Path) -> tuple[str, Optional[str]]:
    """
    Progressive one-page enforcement.
    If compiler available: compile → check pages → apply stages one at a time.
    If no compiler: apply stages 0-2 as reasonable defaults.

    Returns (modified_latex, compilation_error_or_None)
    """
    tex_path.write_text(latex, encoding="utf-8")
    compile_result = _compile_pdf(tex_path)

    if not compile_result["success"]:
        logger.info("No compiler available. Applying default spacing reductions.")
        for stage in SPACING_STAGES[:3]:
            latex = _apply_spacing_stage(latex, stage)
        tex_path.write_text(latex, encoding="utf-8")
        compile_result = _compile_pdf(tex_path)
        return latex, compile_result.get("error")

    if compile_result["pages"] is not None and compile_result["pages"] <= 1:
        logger.info("Resume fits on 1 page. No spacing adjustments needed.")
        return latex, None

    for i, stage in enumerate(SPACING_STAGES):
        latex = _apply_spacing_stage(latex, stage)
        tex_path.write_text(latex, encoding="utf-8")
        compile_result = _compile_pdf(tex_path)

        if compile_result["success"] and compile_result["pages"] is not None:
            if compile_result["pages"] <= 1:
                logger.info(f"Resume fits on 1 page after spacing stage {i + 1}")
                return latex, None

    if compile_result["pages"] and compile_result["pages"] > 1:
        logger.warning(f"Resume is {compile_result['pages']} pages. Trying force-one-page...")
        latex = _force_one_page(latex)
        tex_path.write_text(latex, encoding="utf-8")
        compile_result = _compile_pdf(tex_path)

        if compile_result["success"] and compile_result.get("pages") and compile_result["pages"] <= 1:
            logger.info("Resume fits on 1 page after force-one-page.")
            return latex, None

        pages = compile_result.get("pages", "unknown")
        logger.warning(f"Resume is {pages} pages after all reductions")
        return latex, f"Resume is {pages} pages. May need manual editing."

    return latex, None


# ============================================================
# Main Entry Point
# ============================================================

async def generate_tailored_resume(
    jd_text: str,
    missing_keywords: list[str],
    cv_text: Optional[str] = None,
) -> dict:
    """
    Generate a tailored resume via single LLM call + compile to PDF.

    Returns:
        {
            "latex_source": str,
            "pdf_available": bool,
            "pdf_filename": str or None,
            "tex_filename": str,
            "changes_made": [str],
            "compilation_error": str or None,
        }
    """
    master_cv = cv_text if cv_text else read_master_cv()
    changes = []
    compilation_error = None

    # Step 1: Generate complete modified .tex via LLM
    try:
        logger.info(f"Generating LaTeX with LLM ({len(missing_keywords)} keywords)...")
        generated_latex = await generate_latex_with_llm(master_cv, jd_text, missing_keywords)

        # Step 2: Validate
        validation_errors = _validate_latex(master_cv, generated_latex)
        if validation_errors:
            logger.warning(f"LLM LaTeX validation failed: {validation_errors}")
            # Fallback: use original CV + safe skill injection
            generated_latex = _safe_skill_injection(master_cv, missing_keywords)
            changes.append(f"LLM output had issues ({', '.join(validation_errors)}), used safe fallback")
            changes.append(f"Added {min(len(missing_keywords), 10)} keywords to skills section")
        else:
            changes.append(f"LLM incorporated {len(missing_keywords)} keywords into resume")
            changes.append("Modified bullet points and skills section")

    except Exception as e:
        logger.error(f"LLM generation failed: {e}")
        generated_latex = _safe_skill_injection(master_cv, missing_keywords)
        changes.append(f"LLM generation failed ({e}), used safe fallback")

    # Step 3: Save .tex file (SHA-256 for filename)
    jd_hash = hashlib.sha256(jd_text[:200].encode()).hexdigest()[:8]
    tex_filename = f"resume_{jd_hash}.tex"
    tex_path = UPDATED_DIR / tex_filename
    tex_path.write_text(generated_latex, encoding="utf-8")

    # Step 4: Progressive one-page enforcement + compilation
    generated_latex, compilation_error = _enforce_one_page(generated_latex, tex_path)

    # Check final state
    pdf_path = tex_path.with_suffix(".pdf")
    pdf_available = pdf_path.exists()

    if pdf_available:
        pages = _get_page_count(pdf_path)
        if pages:
            changes.append(f"Compiled to PDF ({pages} page{'s' if pages > 1 else ''})")
        else:
            changes.append("Compiled to PDF")
    else:
        changes.append("PDF compilation not available — download .tex file")

    return {
        "latex_source": generated_latex,
        "pdf_available": pdf_available,
        "pdf_filename": pdf_path.name if pdf_available else None,
        "tex_filename": tex_filename,
        "changes_made": changes,
        "compilation_error": compilation_error,
    }
