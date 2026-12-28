# Android App Doctor

An AI-powered, **strictly read-only** Android application diagnostic assistant built with Python, FastAPI, HTML/CSS/JS, Gemini API, SQLite, and ADB.

> **Current Status:** Stage 1 — Project Scaffold & Health Check

## Safety Scope
- Read-only device access only (never installs/uninstalls apps, pushes files, or modifies settings).
- API keys are loaded strictly from `.env` (never hard-coded in source files).
- Includes planned **logcat paste/upload demo mode** so you can test without an Android phone or ADB.

## Project Structure
```text
android-app-doctor/
├── app/
│   ├── __init__.py
│   ├── main.py          # FastAPI app & GET /api/health endpoint
│   ├── config.py        # Loads .env settings
│   ├── adb_service.py   # Read-only ADB availability check (Stage 1)
│   ├── log_parser.py    # Placeholder for Stage 2
│   ├── ai_doctor.py     # Placeholder for Gemini integration
│   ├── database.py      # Placeholder for SQLite history
│   └── schemas.py       # Pydantic models
├── static/
│   ├── index.html       # Stage 1 health check dashboard
│   ├── styles.css
│   └── app.js
├── data/                # Local SQLite database directory
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

## Setup & Run (Windows PowerShell)

1. **Open the project folder:**
   ```powershell
   cd c:\Users\kk\OneDrive\Desktop\levelx\android-app-doctor
   ```

2. **Create and activate a virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

3. **Install Python dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```

4. **Create your `.env` file from the template:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Open `.env` and add your `GEMINI_API_KEY` when you are ready for the AI diagnosis stage. (Not required for Stage 1!)

5. **Run the FastAPI server:**
   ```powershell
   uvicorn app.main:app --reload
   ```

6. **Verify in your browser:**
   - Dashboard: http://127.0.0.1:8000
   - Health endpoint: http://127.0.0.1:8000/api/health
   - Interactive API docs: http://127.0.0.1:8000/docs

## Optional: Installing ADB Later
To inspect a real Android phone later, download **Android SDK Platform-Tools** and either add its folder to your Windows `PATH` or set `ADB_PATH` in `.env` (for example, `ADB_PATH=C:\Android\platform-tools\adb.exe`).
