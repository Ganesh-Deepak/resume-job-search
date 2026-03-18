"""
LLM Provider Abstraction — v2
Fully async (httpx), retry logic, unified provider registry.
Default: Groq free tier (Llama 3 70B) for keyword extraction
Default: Claude Sonnet 4 for LaTeX generation (best structured output)
Fallback chain: primary → secondary → error
"""
import asyncio
import logging
import json
import re
import httpx

from backend.config import (
    LLM_PROVIDER, LATEX_LLM_PROVIDER,
    GROQ_API_KEY, GEMINI_API_KEY, CLAUDE_API_KEY, OLLAMA_BASE_URL,
)

logger = logging.getLogger(__name__)

# Lazy-initialized async HTTP client (reused across calls)
_http_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0))
    return _http_client


# ============================================================
# Retry decorator
# ============================================================

async def _retry(fn, *args, max_attempts: int = 3, backoff: float = 2.0, **kwargs):
    """Retry an async function with exponential backoff."""
    last_error = None
    for attempt in range(max_attempts):
        try:
            return await fn(*args, **kwargs)
        except Exception as e:
            last_error = e
            if attempt < max_attempts - 1:
                wait = backoff * (2 ** attempt)
                logger.warning(f"{fn.__name__} attempt {attempt + 1} failed: {e}. Retrying in {wait}s...")
                await asyncio.sleep(wait)
    raise last_error


# ============================================================
# LLM-Powered Keyword Extraction
# ============================================================

KEYWORD_EXTRACTION_SYSTEM = """You are a resume optimization expert specializing in Product Management roles in India.

You will be given:
1. A job description (JD)
2. A candidate's current resume text
3. A raw list of keywords extracted by automated NLP tools (these are NOISY — many are filler)

Your task: From the raw keyword list AND the JD, identify the keywords that:
- Are genuinely important for ATS (Applicant Tracking System) matching for this specific role
- Can be truthfully added to this candidate's resume based on their actual experience
- Are NOT filler words, generic phrases, or soft skills that every resume already implies

Rules:
- IGNORE generic terms like "strong communication", "team player", "problem-solving", "looking for", "responsibilities include", "years of experience", "fast-paced environment", etc.
- FOCUS on: hard skills, tools, frameworks, methodologies, metrics, domain-specific terms, certifications, technical competencies
- Only include keywords the candidate could plausibly claim based on their existing experience
- Do NOT stretch — if they lack clear evidence of a skill, exclude it
- Prioritize keywords that appear in the JD's requirements/must-haves section over nice-to-haves
- Look at what the JD specifically emphasizes and weight those terms higher
- Return 8-15 high-impact keywords maximum, not a laundry list

Output ONLY valid JSON, no markdown fences, no explanation outside the JSON:
{
  "keywords_to_add": ["keyword1", "keyword2"],
  "keywords_already_present": ["keyword1", "keyword2"],
  "ats_score_before": <number 0-100>,
  "ats_score_after": <number 0-100>,
  "reasoning": "1-2 sentence explanation of keyword selection strategy"
}"""


def _extract_candidate_context(cv_text: str) -> str:
    """Extract a brief candidate context summary from CV text for LLM prompts."""
    # Look for name, company, role from common CV patterns
    lines = cv_text[:2000].split('\n')
    context_parts = []

    for line in lines:
        line = line.strip()
        # Skip LaTeX commands and empty lines
        if not line or line.startswith('%') or line.startswith('\\usepackage'):
            continue
        # Look for key info
        if any(kw in line.lower() for kw in ['product manager', 'product owner', 'pm ', 'associate']):
            clean = re.sub(r'\\[a-zA-Z]+\{?', '', line)
            clean = re.sub(r'[{}\\%&$#_^~]', '', clean).strip()
            if clean and len(clean) > 5:
                context_parts.append(clean)
        if len(context_parts) >= 3:
            break

    return "; ".join(context_parts) if context_parts else "a Product Manager candidate"


async def extract_keywords_with_llm(jd_text: str, cv_text: str, raw_nlp_keywords: list[str]) -> dict:
    """
    Use LLM to filter noisy NLP keywords into genuinely useful ones.
    Returns parsed JSON with keywords_to_add, keywords_already_present, scores.
    """
    candidate_context = _extract_candidate_context(cv_text)

    prompt = f"""JOB DESCRIPTION:
{jd_text[:3000]}

CANDIDATE RESUME:
{cv_text[:3000]}

CANDIDATE CONTEXT: {candidate_context}

RAW NLP KEYWORDS (many are noise — filter carefully):
{', '.join(raw_nlp_keywords[:60])}

Analyze and return the JSON response:"""

    try:
        result = await _retry(_call_llm, prompt, system=KEYWORD_EXTRACTION_SYSTEM, max_tokens=800)

        # Strip markdown fences if LLM wraps in ```json
        result = _strip_markdown_fences(result)
        parsed = json.loads(result)

        return {
            "keywords_to_add": parsed.get("keywords_to_add", []),
            "keywords_already_present": parsed.get("keywords_already_present", []),
            "ats_score_before": float(parsed.get("ats_score_before", 0)),
            "ats_score_after": float(parsed.get("ats_score_after", 0)),
            "reasoning": parsed.get("reasoning", ""),
        }

    except json.JSONDecodeError as e:
        logger.error(f"LLM returned invalid JSON: {e}")
        return None
    except Exception as e:
        logger.error(f"LLM keyword extraction failed: {e}")
        return None


# ============================================================
# Job Relevance Filtering
# ============================================================

JOB_RELEVANCE_SYSTEM = """You are a job relevance filter for a Product Management job search.

The candidate is looking for: Product Manager, Associate Product Manager (APM), Junior PM, Growth PM, Digital PM, Technical PM roles.

Given a list of job titles scraped from job boards, classify each as RELEVANT or IRRELEVANT.

RELEVANT examples: Product Manager, Associate Product Manager, APM, Senior PM, Group PM, Director of Product, Growth PM, Digital Product Manager, Product Owner, Product Lead, Product Analyst (borderline but ok)

IRRELEVANT examples: Platform Engineer, Software Engineer, Engineering Manager, Data Engineer, DevOps Engineer, QA Engineer, UI/UX Designer, Sales Manager, Marketing Manager (unless it says "Product Marketing Manager"), Business Analyst (unless it says "Product Analyst"), Project Manager (different from Product Manager), Scrum Master

Output ONLY a JSON array of the RELEVANT job titles, nothing else. No markdown fences."""


async def filter_relevant_jobs(job_titles: list[str]) -> list[str]:
    """
    Use LLM to filter job titles — keep only PM/APM relevant roles.
    Returns list of relevant titles.
    """
    if not job_titles:
        return []

    prompt = f"""Filter these scraped job titles. Return ONLY the ones relevant to Product Management roles:

{json.dumps(job_titles[:50])}

Return JSON array of relevant titles:"""

    try:
        result = await _retry(_call_llm, prompt, system=JOB_RELEVANCE_SYSTEM, max_tokens=1000)
        result = _strip_markdown_fences(result)
        return json.loads(result)
    except Exception as e:
        logger.warning(f"LLM job relevance filter failed: {e}")
        return job_titles  # Return all if LLM fails — don't lose data


# ============================================================
# Bullet Point Rewriting
# ============================================================

BULLET_REWRITE_SYSTEM = """You are a resume optimization expert. You rewrite resume bullet points to incorporate specific ATS keywords while maintaining complete truthfulness.

Rules:
- Keep ALL factual claims, metrics, and numbers exactly as they are
- Do NOT invent new achievements, numbers, or responsibilities
- Weave the keywords in naturally — not as an appended list
- Keep roughly the same length (within 15% of original word count)
- Maintain professional, action-oriented tone
- Output ONLY the rewritten bullet text, nothing else — no quotes, no prefix"""


async def rewrite_bullet(original_bullet: str, keywords_to_add: list[str], context: str = "") -> str:
    """
    Rewrite a resume bullet point to naturally incorporate missing keywords.
    """
    prompt = f"""Original bullet:
{original_bullet}

Keywords to incorporate: {', '.join(keywords_to_add)}

{f'Job context: {context}' if context else ''}

Rewritten bullet:"""

    return await _retry(_call_llm, prompt, system=BULLET_REWRITE_SYSTEM)


async def suggest_skill_placement(keyword: str, skill_categories: dict[str, str]) -> str:
    """
    Suggest which skill category a keyword best fits into.
    Returns the category name.
    """
    categories_str = "\n".join(f"- {cat}: {skills}" for cat, skills in skill_categories.items())

    prompt = f"""Given these resume skill categories:
{categories_str}

Which category does "{keyword}" best fit into?
Reply with ONLY the category name, nothing else."""

    result = await _retry(_call_llm, prompt)
    result = result.strip().rstrip(":")

    for cat in skill_categories:
        if cat.lower() in result.lower() or result.lower() in cat.lower():
            return cat

    return list(skill_categories.keys())[0]


# ============================================================
# Full LaTeX Resume Generation (single LLM call)
# ============================================================

LATEX_GENERATION_SYSTEM = r"""You are an expert LaTeX resume editor. You modify resumes to incorporate ATS keywords while preserving exact formatting and structure.

You will receive:
1. A complete LaTeX resume source file (the master CV)
2. A job description
3. A list of keywords to incorporate

Your task: Output the COMPLETE modified .tex file incorporating the keywords.

STRICT RULES — violating any of these makes the output useless:

1. OUTPUT FORMAT: Output ONLY the raw .tex source. Start with \documentclass and end with \end{document}. No markdown fences. No commentary. No explanation. No ```latex wrapping.

2. PRESERVE EVERYTHING:
   - Keep ALL \usepackage declarations and preamble commands exactly as-is
   - Keep ALL custom command definitions (\resumeItem, \resumeSubheading, etc.) exactly as-is — do NOT modify their definitions
   - Keep ALL section headings: Education, Experience, Key Projects, Technical Skills, Leadership & Awards
   - Keep ALL company names, job titles, dates, locations, CGPA values unchanged
   - Keep ALL metrics and numbers (15%, 40%, 800+, 92%, 79%, 12%, 48%, etc.) exactly as they appear
   - Keep ALL \textbf{} formatting on metrics and labels
   - Keep ALL \vspace{} values unchanged
   - Keep the \geometry{} and margin settings unchanged
   - Keep the education table EXACTLY as-is — do NOT modify the tabularx table structure
   - Keep ALL \addtolength commands unchanged

3. CRITICAL LaTeX SYNTAX:
   - Use \& for ampersands (not plain &)
   - Use \% for percent signs (not plain %)
   - Keep \\ for line breaks in tabular environments
   - Ensure all braces {} are properly matched and balanced
   - Do NOT double-escape backslashes (use \textbf not \\textbf)
   - Do NOT introduce any new LaTeX packages or commands
   - Keep \resumeItem{...} as single-brace wrapping — do NOT nest extra braces

4. WHERE TO ADD KEYWORDS:
   - Technical Skills section: append relevant keywords to the correct category's comma-separated list
   - Experience/Project bullet points: naturally weave keywords into existing \resumeItem{} text
   - Do NOT add new sections, subsections, or \resumeSubheading entries
   - Do NOT add new \resumeItem entries — only modify existing ones

5. HOW TO MODIFY BULLETS:
   - Keep the \textbf{Label:} prefix if the bullet has one
   - Keep all existing \textbf{metrics} wrapped in \textbf{}
   - Weave keywords into the sentence flow naturally
   - Do NOT just append keywords at the end of a bullet
   - Keep roughly the same bullet length — be concise
   - Replace verbose phrases with tighter equivalents that include the keyword

6. SCOPE: Modify at most 3-4 bullet points and add at most 8-10 skills. Less is more — only change what genuinely improves ATS matching for this specific JD.

7. ONE PAGE FIT: The resume MUST fit on exactly 1 page. When modifying bullet points, make modified bullets slightly MORE concise than the original."""


async def generate_latex_with_llm(master_cv: str, jd_text: str, keywords: list[str]) -> str:
    """
    Generate a complete modified .tex file using LLM.
    Uses LATEX_LLM_PROVIDER (defaults to Claude Sonnet 4 for best structured output).
    """
    prompt = f"""MASTER CV (LaTeX source):
{master_cv}

JOB DESCRIPTION:
{jd_text[:2500]}

KEYWORDS TO INCORPORATE:
{', '.join(keywords)}

Generate the complete modified .tex file:"""

    result = await _retry(
        _call_latex_llm, prompt, system=LATEX_GENERATION_SYSTEM, max_tokens=16000,
        max_attempts=2, backoff=5.0
    )

    # Strip markdown fences if present
    result = _strip_markdown_fences(result)

    # Ensure it starts with \documentclass
    if r"\documentclass" in result:
        idx = result.index(r"\documentclass")
        result = result[idx:]

    return result


# ============================================================
# Utility: Strip markdown fences
# ============================================================

def _strip_markdown_fences(text: str) -> str:
    """Strip ```json, ```latex, etc. fences from LLM output."""
    text = text.strip()
    if text.startswith("```"):
        first_newline = text.find("\n")
        if first_newline != -1:
            text = text[first_newline + 1:]
        else:
            text = text[3:]
    if text.endswith("```"):
        text = text[:-3].rstrip()
    return text.strip()


# ============================================================
# Provider Registry & Router
# ============================================================

PROVIDERS = {}  # populated lazily below


async def _call_llm(prompt: str, system: str = "You are a resume optimization expert. Be concise and precise.", max_tokens: int = 500) -> str:
    """Route to the configured LLM provider with retry."""
    provider = LLM_PROVIDER.lower()
    _ensure_providers()

    if provider not in PROVIDERS:
        raise ValueError(f"Unknown LLM provider: {provider}. Use: {', '.join(PROVIDERS.keys())}")

    return await PROVIDERS[provider](prompt, system, max_tokens)


async def _call_latex_llm(prompt: str, system: str, max_tokens: int = 5000) -> str:
    """Route to the LATEX_LLM_PROVIDER with fallback chain."""
    provider = LATEX_LLM_PROVIDER.lower()
    _ensure_providers()
    logger.info(f"LaTeX generation using: {provider}")

    if provider not in PROVIDERS:
        raise ValueError(f"Unknown LATEX_LLM_PROVIDER: {provider}")

    # Try primary provider, fallback chain: primary → groq → gemini
    try:
        return await PROVIDERS[provider](prompt, system, max_tokens)
    except Exception as e:
        logger.warning(f"{provider} failed ({e}), trying fallback...")
        # Fallback chain
        fallbacks = [p for p in ["gemini", "groq"] if p != provider and _provider_available(p)]
        for fb in fallbacks:
            try:
                logger.info(f"Falling back to {fb} for LaTeX generation")
                return await PROVIDERS[fb](prompt, system, max_tokens)
            except Exception as e2:
                logger.warning(f"Fallback {fb} also failed: {e2}")
        raise


def _provider_available(provider: str) -> bool:
    """Check if a provider has its API key configured."""
    return {
        "groq": bool(GROQ_API_KEY),
        "gemini": bool(GEMINI_API_KEY),
        "claude": bool(CLAUDE_API_KEY),
        "ollama": True,  # local, always "available"
    }.get(provider, False)


def _ensure_providers():
    """Lazily populate the provider registry."""
    if PROVIDERS:
        return
    PROVIDERS["groq"] = _call_groq
    PROVIDERS["gemini"] = _call_gemini
    PROVIDERS["claude"] = _call_claude
    PROVIDERS["ollama"] = _call_ollama


# ============================================================
# Provider Implementations (all async with httpx)
# ============================================================

async def _call_groq(prompt: str, system: str, max_tokens: int) -> str:
    """Call Groq API (Llama 3.3 70B, free tier) — async."""
    if not GROQ_API_KEY:
        raise ValueError("GROQ_API_KEY not set. Get one free at https://console.groq.com")

    client = _get_client()
    resp = await client.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "model": "llama-3.3-70b-versatile",
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.3,
            "max_tokens": max_tokens,
        },
    )
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"].strip()


async def _call_gemini(prompt: str, system: str, max_tokens: int) -> str:
    """Call Google Gemini Flash (free tier) — async with retry on rate limit."""
    if not GEMINI_API_KEY:
        raise ValueError("GEMINI_API_KEY not set. Get one free at https://aistudio.google.com/apikey")

    client = _get_client()
    # API key in header, not URL query string (security best practice)
    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"

    payload = {
        "contents": [{"parts": [{"text": f"{system}\n\n{prompt}"}]}],
        "generationConfig": {
            "temperature": 0.3,
            "maxOutputTokens": max_tokens,
            "thinkingConfig": {"thinkingBudget": 1024},
        },
    }

    for attempt in range(3):
        resp = await client.post(
            url,
            headers={"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"},
            json=payload,
        )
        if resp.status_code == 429 and attempt < 2:
            wait = (attempt + 1) * 10
            logger.warning(f"Gemini rate limited, retrying in {wait}s (attempt {attempt + 1}/3)")
            await asyncio.sleep(wait)  # async sleep, not blocking
            continue
        resp.raise_for_status()
        data = resp.json()
        candidate = data["candidates"][0]
        parts = candidate.get("content", {}).get("parts", [])
        for part in reversed(parts):
            if "text" in part:
                return part["text"].strip()
        raise ValueError(f"Gemini returned no text: {candidate.get('finishReason', 'unknown')}")

    resp.raise_for_status()
    return ""


async def _call_ollama(prompt: str, system: str, max_tokens: int) -> str:
    """Call local Ollama instance — async."""
    client = _get_client()
    try:
        resp = await client.post(
            f"{OLLAMA_BASE_URL}/api/generate",
            json={
                "model": "mistral",
                "system": system,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.3, "num_predict": max_tokens},
            },
        )
        resp.raise_for_status()
        return resp.json()["response"].strip()
    except httpx.ConnectError:
        raise ValueError(f"Ollama not running at {OLLAMA_BASE_URL}. Start it with: ollama serve")


async def _call_claude(prompt: str, system: str, max_tokens: int) -> str:
    """Call Claude API (Sonnet 4) — async."""
    if not CLAUDE_API_KEY:
        raise ValueError("CLAUDE_API_KEY not set.")

    client = _get_client()
    resp = await client.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": CLAUDE_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": "claude-sonnet-4-20250514",
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        },
    )
    resp.raise_for_status()
    data = resp.json()
    return data["content"][0]["text"].strip()
