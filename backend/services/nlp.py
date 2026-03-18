"""
NLP Keyword Extraction Pipeline
Uses spaCy + KeyBERT + TF-IDF (all free, all local) to extract and compare keywords.
"""
import re
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# Lazy-loaded globals
_nlp = None
_kw_model = None

# PM domain terms for better matching
PM_SKILLS = {
    "product management", "product roadmap", "prd", "user stories", "backlog",
    "agile", "scrum", "sprint planning", "jira", "okrs", "kpis", "a/b testing",
    "user research", "wireframing", "figma", "sql", "analytics", "ga4",
    "firebase", "power bi", "tableau", "gtm", "seo", "sem", "cro",
    "stakeholder management", "cross-functional", "data-driven", "mvp",
    "product-market fit", "go-to-market", "uat", "sdk", "api", "saas",
    "b2b", "b2c", "retention", "acquisition", "funnel", "cohort analysis",
    "nps", "csat", "user persona", "journey mapping", "design thinking",
    "competitive analysis", "market research", "pricing strategy", "safe",
    "kanban", "confluence", "notion", "miro", "mixpanel", "amplitude",
    "clevertap", "appsflyer", "hubspot", "quicksight", "excel",
    "python", "r", "data visualization", "hypothesis testing",
    "feature prioritization", "rice", "moscow", "impact-effort",
    "north star metric", "release planning", "dependency management",
}


def _load_spacy():
    global _nlp
    if _nlp is None:
        import spacy
        try:
            _nlp = spacy.load("en_core_web_sm")
        except OSError:
            logger.warning("spaCy model not found. Run: python -m spacy download en_core_web_sm")
            _nlp = spacy.blank("en")
    return _nlp


def _load_keybert():
    global _kw_model
    if _kw_model is None:
        try:
            from keybert import KeyBERT
            _kw_model = KeyBERT(model="all-MiniLM-L6-v2")
        except Exception as e:
            logger.warning(f"KeyBERT failed to load: {e}")
            _kw_model = None
    return _kw_model


def _clean_text(text: str) -> str:
    """Normalize text for comparison."""
    text = re.sub(r'\\[a-zA-Z]+\{?', ' ', text)  # strip LaTeX commands
    text = re.sub(r'[{}\\%&$#_^~]', ' ', text)   # strip LaTeX special chars
    text = re.sub(r'\s+', ' ', text).strip()
    return text


def _extract_spacy_keywords(text: str) -> list[str]:
    """Extract keywords using spaCy NER + noun chunks."""
    nlp = _load_spacy()
    doc = nlp(text[:100000])  # limit input size

    keywords = set()

    # Noun chunks (multi-word phrases)
    for chunk in doc.noun_chunks:
        phrase = chunk.text.strip().lower()
        if len(phrase) > 2 and len(phrase.split()) <= 4:
            keywords.add(phrase)

    # Named entities
    for ent in doc.ents:
        if ent.label_ in ("ORG", "PRODUCT", "SKILL", "WORK_OF_ART", "EVENT"):
            keywords.add(ent.text.strip().lower())

    return list(keywords)


def _extract_keybert_keywords(text: str, top_n: int = 30) -> list[tuple[str, float]]:
    """Extract keywords using KeyBERT with sentence transformers."""
    kw_model = _load_keybert()
    if kw_model is None:
        return []

    try:
        keywords = kw_model.extract_keywords(
            text,
            keyphrase_ngram_range=(1, 3),
            stop_words="english",
            top_n=top_n,
            use_mmr=True,
            diversity=0.5,
        )
        return keywords  # list of (keyword, score) tuples
    except Exception as e:
        logger.warning(f"KeyBERT extraction failed: {e}")
        return []


def _extract_tfidf_keywords(jd_text: str, cv_text: str, top_n: int = 30) -> list[tuple[str, float]]:
    """Find keywords with high TF-IDF in JD but low/zero in CV."""
    from sklearn.feature_extraction.text import TfidfVectorizer

    vectorizer = TfidfVectorizer(
        ngram_range=(1, 3),
        stop_words="english",
        max_features=500,
        min_df=1,
    )

    try:
        tfidf_matrix = vectorizer.fit_transform([jd_text, cv_text])
        feature_names = vectorizer.get_feature_names_out()

        jd_scores = tfidf_matrix[0].toarray().flatten()
        cv_scores = tfidf_matrix[1].toarray().flatten()

        # Keywords high in JD, low in CV = gaps
        gaps = []
        for i, feature in enumerate(feature_names):
            if jd_scores[i] > 0.05 and cv_scores[i] < 0.02:
                gaps.append((feature, float(jd_scores[i])))

        gaps.sort(key=lambda x: x[1], reverse=True)
        return gaps[:top_n]
    except Exception as e:
        logger.warning(f"TF-IDF extraction failed: {e}")
        return []


def _normalize_keyword(kw: str) -> str:
    """Normalize a keyword for deduplication."""
    kw = kw.lower().strip()
    kw = re.sub(r'[^\w\s/\-\+]', '', kw)
    kw = re.sub(r'\s+', ' ', kw)
    return kw


def _is_valid_keyword(kw: str) -> bool:
    """Filter out noise keywords."""
    kw = kw.strip()
    if len(kw) < 2 or len(kw) > 60:
        return False
    # Filter pure numbers, single chars, common filler
    if re.match(r'^[\d\s]+$', kw):
        return False
    stopwords = {
        "the", "and", "for", "with", "that", "this", "from", "will", "have",
        "has", "are", "was", "been", "being", "would", "should", "could",
        "able", "work", "working", "experience", "year", "years", "role",
        "team", "company", "join", "looking", "strong", "good", "must",
        "required", "preferred", "candidate", "ideal", "responsibilities",
        "qualifications", "requirements", "about", "you", "your", "our",
        "job", "position", "opportunity", "etc", "including", "ensure",
    }
    if kw in stopwords:
        return False
    return True


def extract_keywords(jd_text: str, cv_text: Optional[str] = None) -> dict:
    """
    Main extraction pipeline. Combines spaCy + KeyBERT + TF-IDF.

    Returns:
        {
            "jd_keywords": [...],
            "cv_keywords": [...],
            "matched": [...],
            "missing_applicable": [...],
            "missing_stretch": [...],
            "ats_score_before": float,
            "ats_score_after": float,
            "keyword_details": [{"keyword", "category", "importance"}, ...]
        }
    """
    clean_jd = _clean_text(jd_text)
    clean_cv = _clean_text(cv_text) if cv_text else ""

    # --- Extract from JD ---
    jd_keywords = set()

    # 1. spaCy
    spacy_kws = _extract_spacy_keywords(clean_jd)
    for kw in spacy_kws:
        nkw = _normalize_keyword(kw)
        if _is_valid_keyword(nkw):
            jd_keywords.add(nkw)

    # 2. KeyBERT
    keybert_kws = _extract_keybert_keywords(clean_jd, top_n=30)
    keybert_scores = {}
    for kw, score in keybert_kws:
        nkw = _normalize_keyword(kw)
        if _is_valid_keyword(nkw):
            jd_keywords.add(nkw)
            keybert_scores[nkw] = score

    # 3. PM domain matching — check which PM skills appear in JD
    jd_lower = clean_jd.lower()
    for skill in PM_SKILLS:
        if skill in jd_lower:
            jd_keywords.add(skill)

    # --- Extract from CV ---
    cv_keywords = set()
    if clean_cv:
        spacy_cv = _extract_spacy_keywords(clean_cv)
        for kw in spacy_cv:
            nkw = _normalize_keyword(kw)
            if _is_valid_keyword(nkw):
                cv_keywords.add(nkw)

        for skill in PM_SKILLS:
            if skill in clean_cv.lower():
                cv_keywords.add(skill)

        keybert_cv = _extract_keybert_keywords(clean_cv, top_n=30)
        for kw, _ in keybert_cv:
            nkw = _normalize_keyword(kw)
            if _is_valid_keyword(nkw):
                cv_keywords.add(nkw)

    # --- TF-IDF gap analysis ---
    tfidf_gaps = []
    if clean_cv:
        tfidf_gaps = _extract_tfidf_keywords(clean_jd, clean_cv, top_n=20)
        for kw, score in tfidf_gaps:
            nkw = _normalize_keyword(kw)
            if _is_valid_keyword(nkw):
                jd_keywords.add(nkw)

    # --- Classify ---
    cv_text_lower = clean_cv.lower() if clean_cv else ""
    matched = []
    missing_applicable = []
    missing_stretch = []
    keyword_details = []

    for kw in sorted(jd_keywords):
        importance = keybert_scores.get(kw, 0.3)

        # Check if keyword (or close variant) exists in CV
        kw_in_cv = (
            kw in cv_keywords
            or kw in cv_text_lower
            or any(kw in cv_kw or cv_kw in kw for cv_kw in cv_keywords if len(cv_kw) > 3)
        )

        if kw_in_cv:
            matched.append(kw)
            keyword_details.append({"keyword": kw, "category": "matched", "importance": importance})
        elif kw in PM_SKILLS or importance > 0.2:
            # PM-relevant or high-importance = likely applicable
            missing_applicable.append(kw)
            keyword_details.append({"keyword": kw, "category": "missing_applicable", "importance": importance})
        else:
            missing_stretch.append(kw)
            keyword_details.append({"keyword": kw, "category": "missing_stretch", "importance": importance})

    # --- ATS Score ---
    total = len(jd_keywords) if jd_keywords else 1
    ats_before = round((len(matched) / total) * 100, 1)
    ats_after = round(((len(matched) + len(missing_applicable)) / total) * 100, 1)

    return {
        "jd_keywords": sorted(jd_keywords),
        "cv_keywords": sorted(cv_keywords),
        "matched": matched,
        "missing_applicable": missing_applicable,
        "missing_stretch": missing_stretch,
        "ats_score_before": ats_before,
        "ats_score_after": min(ats_after, 95.0),  # cap at 95 to be realistic
        "total_jd_keywords": total,
        "keyword_details": keyword_details,
    }


def quick_ats_score(jd_text: str, cv_text: str) -> float:
    """Fast ATS score using only TF-IDF (no KeyBERT). For batch scoring scraped jobs."""
    clean_jd = _clean_text(jd_text)
    clean_cv = _clean_text(cv_text)

    jd_lower = clean_jd.lower()
    cv_lower = clean_cv.lower()

    # Simple keyword overlap using PM domain terms + JD words
    jd_terms = set()
    for skill in PM_SKILLS:
        if skill in jd_lower:
            jd_terms.add(skill)

    # Add significant JD words (2+ chars, not stopwords)
    jd_words = set(re.findall(r'\b[a-z][a-z\-/]+\b', jd_lower))
    common_words = {
        "the", "and", "for", "with", "that", "this", "from", "will", "have",
        "are", "was", "been", "would", "should", "could", "work", "team",
        "role", "experience", "years", "about", "our", "you", "your",
        "looking", "join", "company", "required", "preferred", "strong",
    }
    jd_words -= common_words
    jd_terms.update(jd_words)

    if not jd_terms:
        return 0.0

    matched = sum(1 for t in jd_terms if t in cv_lower)
    return round((matched / len(jd_terms)) * 100, 1)
