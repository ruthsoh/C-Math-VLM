# C-Math Web Marker

## 1. Setup (one-time)

Install Python 3.10+ (3.11 or 3.12 recommended), then open a terminal in this folder:

```bash
python -m venv .venv
```

Activate the environment:

**Windows PowerShell**
```powershell
.venv\\Scripts\\Activate.ps1
```

**Windows Command Prompt**
```bat
.venv\\Scripts\\activate.bat
```

**macOS / Linux**
```bash
source .venv/bin/activate
```

Install packages:

```bash
python -m pip install -r requirements.txt
```

Copy `.env.example` to `.env` and add your OpenRouter API key to `OPENROUTER_API_KEYS`.

## 2. Create the first tutor

```bash
python create_tutor.py
```

The SQLite database and tables are created automatically when this script imports the application. Create one account for each authorised tutor.

## 3. Run the website

```bash
python run.py
```

The server starts and attempts to open `http://127.0.0.1:8000` in your default browser. Log in using the tutor account. Keep the terminal open while testing; press `Ctrl+C` to stop.

## Notes

- The app uses SQLite and automatically adds the `session_id` column to an older `markschemes` table. Existing mark schemes without a session owner are deleted because they cannot safely be assigned to a tutor.
- Mark schemes and marking statistics are linked to the login session and removed when the session is deleted on logout. Expired sessions are cleaned up at startup and rejected on use.
- `COOKIE_SECURE=false` is suitable only for local HTTP testing. Set it to `true` when deployed over HTTPS.
- Uploads currently accept image files. PDF upload, drag-and-drop, and multi-student detection from a single photograph are not implemented in this version.
- AI-generated marks are suggestions. Tutors should review them before using or exporting results.
