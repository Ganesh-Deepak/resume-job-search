import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# Paths
BASE_DIR = Path(__file__).resolve().parent.parent
MAIN_CV_PATH = BASE_DIR / "main_cv" / "main.tex"
UPDATED_DIR = Path(os.getenv("UPDATED_DIR", str(BASE_DIR / "updated")))
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = DATA_DIR / "jobs.db"
FRONTEND_DIR = BASE_DIR / "frontend"

# Ensure output dirs exist
UPDATED_DIR.mkdir(exist_ok=True)
DATA_DIR.mkdir(exist_ok=True)

# LLM
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq")
LATEX_LLM_PROVIDER = os.getenv("LATEX_LLM_PROVIDER", "gemini")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
CLAUDE_API_KEY = os.getenv("CLAUDE_API_KEY", "")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")

# PDF Compilation
ALLOW_REMOTE_COMPILATION = os.getenv("ALLOW_REMOTE_COMPILATION", "true").lower() == "true"

# SerpAPI
SERPAPI_KEY = os.getenv("SERPAPI_KEY", "")

# Server
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))

# Access control (optional — for sharing with friends)
APP_SECRET = os.getenv("APP_SECRET", "")
