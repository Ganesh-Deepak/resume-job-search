#!/bin/bash
# Job Application Pipeline — Setup Script
# Run this once to install all dependencies and get the app running.

set -e

echo "=== Job Application Pipeline Setup ==="

# Check Python
if ! command -v python3 &> /dev/null && ! command -v python &> /dev/null; then
    echo "ERROR: Python 3.8+ is required. Install from https://python.org"
    exit 1
fi

PYTHON=$(command -v python3 || command -v python)
echo "Using Python: $($PYTHON --version)"

# Create virtual environment
if [ ! -d "venv" ]; then
    echo "Creating virtual environment..."
    $PYTHON -m venv venv
fi

# Activate venv
if [ -f "venv/Scripts/activate" ]; then
    source venv/Scripts/activate  # Windows Git Bash
elif [ -f "venv/bin/activate" ]; then
    source venv/bin/activate  # Linux/Mac
fi

# Install dependencies
echo "Installing Python dependencies..."
pip install -r requirements.txt

# Download spaCy model
echo "Downloading spaCy language model..."
python -m spacy download en_core_web_sm

# Create .env from example if not exists
if [ ! -f ".env" ]; then
    cp .env.example .env
    echo "Created .env from .env.example — please add your API keys!"
fi

# Create output directories
mkdir -p updated data

# Check for pdflatex
if command -v pdflatex &> /dev/null; then
    echo "pdflatex found — PDF generation enabled"
else
    echo "NOTE: pdflatex not found. Install MiKTeX or TeX Live for PDF generation."
    echo "  Windows: https://miktex.org/download"
    echo "  The app will still generate .tex files without it."
fi

echo ""
echo "=== Setup Complete ==="
echo ""
echo "Next steps:"
echo "  1. Edit .env and add your GROQ_API_KEY (free: https://console.groq.com)"
echo "  2. Run the app:  python -m backend.main"
echo "  3. Open http://localhost:8000 in your browser"
echo ""
