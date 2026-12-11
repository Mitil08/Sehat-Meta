====================================================================
Medi AI Care Companion - Client Deliverable Guide (Windows 10 / 11)
====================================================================

How to set up and run on any Windows laptop:

1. Extract this entire ZIP folder to a folder on your PC.

2. Double-click:  setup.bat
   What it does automatically (and skips anything already installed):
   - Checks for supported Python 3.12 (reports clearly if unavailable)
      - Creates a Python 3.12 virtual environment (.venv)
   - Installs all required dependencies from requirements.txt into .venv
   - Checks for Ollama (installs Ollama if missing)
   - Starts Ollama and pulls the gemma3:1b model (skips if already downloaded)
   - Creates .env configured for local Ollama (skips if .env exists)

3. Double-click:  run_app.bat
   What it does:
   - Ensures Ollama and gemma3:1b are ready
   - Runs app.py inside the .venv virtual environment
   - Automatically opens http://localhost:5000 in your browser

4. Register an account on the Login/Register page and start chatting or
   speaking in English, Telugu, Hindi, or Tamil!

Notes:
- To stop the server, press Ctrl+C in the run_app.bat window or close it.
- Keep the run_app.bat window open while using the application.

Development testing
-------------------
- Create a virtual environment using Python 3.12.
- Install runtime packages: `python -m pip install -r requirements.txt`
- Install test packages: `python -m pip install -r requirements-dev.txt`
- Run tests: `python -m pytest -q test_app.py test_storage_service.py`
- Test files use temporary databases and directories; they do not use the original
  `.env`, `instance/`, or `medi_ai.db`.

Medical disclaimer
------------------
Sehat Meta is an educational application. It does not provide diagnosis, prescribe
treatment, or replace professional medical judgment. AI or FHIR integrations are
not production certifications or clinical validation.
