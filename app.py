"""C-Math Web Marker: subject-neutral VLM marking backend (FastAPI + SQLite).
Reused ideas from the earlier Android project: key rotation, model fallback, JSON repair,
M/A/Penalty mark structure, 0-1000 normalised boxes with ink snapping. Dropped: all
truth-table / Venn / logic-symbol code (subject specific) and PostgreSQL."""
import asyncio, base64, io, json, os, re
import sqlite3, threading, uuid, hashlib, secrets
from datetime import datetime, timedelta, timezone
from fastapi import Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pwdlib import PasswordHash
from pathlib import Path
import httpx, numpy as np
from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, UploadFile
from PIL import Image, ImageOps
import pymupdf

from prompts import SYS, build_scheme_prompt, build_grade_prompt

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

SESSION_COOKIE_NAME = os.getenv("SESSION_COOKIE_NAME", "cmath_session")
SESSION_EXPIRE_HOURS = max(1, int(os.getenv("SESSION_EXPIRE_HOURS", "8")))
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").strip().lower() == "true"
password_hash = PasswordHash.recommended()


KEYS = [k.strip() for k in (os.getenv("OPENROUTER_API_KEYS") or os.getenv("OPENROUTER_API_KEY", "")).split(",") if k.strip()]
MODELS = [m.strip() for m in os.getenv("VLM_MODELS", "google/gemini-2.5-flash,google/gemini-2.5-flash-lite").split(",") if m.strip()]
ALLOWED_MODELS = {
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
}
URL = "https://openrouter.ai/api/v1/chat/completions"
MAX_SIDE = 1600
MAX_FILE_SIZE = 15 * 1024 * 1024
MAX_FILES_PER_BATCH = 50
MAX_PDF_PAGES = 30
http = httpx.AsyncClient(timeout=120)
_ki = 0

# ---------- storage (SQLite: no database server to install) ----------
# ---------- database ----------

_lock = threading.RLock()
DB_PATH = str((BASE_DIR / os.getenv("DB_PATH", "marker.db")).resolve())

db = sqlite3.connect(
    DB_PATH,
    check_same_thread=False
)

db.execute("PRAGMA foreign_keys = ON")
db.execute("PRAGMA journal_mode = WAL")
db.execute("PRAGMA busy_timeout = 10000")

db.execute("""
CREATE TABLE IF NOT EXISTS admin_sessions (
    token_hash TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
)
""")
db.commit()

# ---------- tutor invitation codes ----------

db.execute("""
CREATE TABLE IF NOT EXISTS invitation_codes (
    code_hash TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
)
""")

db.commit()

db.execute("""
CREATE TABLE IF NOT EXISTS tutors (
    tutor_id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    is_active INTEGER DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
)
""")

# Add is_active column if it does not already exist
tutor_columns = [
    row[1] for row in db.execute("PRAGMA table_info(tutors)").fetchall()
]

if "is_active" not in tutor_columns:
    db.execute("""
        ALTER TABLE tutors
        ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1
    """)

db.commit()

db.execute("""
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    token_hash TEXT UNIQUE NOT NULL,
    tutor_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,

    FOREIGN KEY (tutor_id)
    REFERENCES tutors(tutor_id)
    ON DELETE CASCADE
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS markschemes (
    id TEXT PRIMARY KEY,
    session_id TEXT,
    name TEXT,
    data TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
)
""")

# Upgrade an older database created before session-based ownership was added.
scheme_columns = {row[1] for row in db.execute("PRAGMA table_info(markschemes)").fetchall()}
if "session_id" not in scheme_columns:
    db.execute("ALTER TABLE markschemes ADD COLUMN session_id TEXT REFERENCES sessions(session_id) ON DELETE CASCADE")
    # Old schemes cannot safely be attributed to a tutor; discard them.
    db.execute("DELETE FROM markschemes WHERE session_id IS NULL")

db.commit()

db.execute("""
CREATE TABLE IF NOT EXISTS marking_statistics (

    statistic_id TEXT PRIMARY KEY,

    session_id TEXT NOT NULL,

    filename TEXT,

    total_marks REAL,

    possible_marks REAL,

    percentage REAL,

    created_at TEXT DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY (session_id)
    REFERENCES sessions(session_id)
    ON DELETE CASCADE

)
""")

db.commit()

def sql(q, *a):
    with _lock:
        cur = db.execute(q, a)
        db.commit()
        return cur.fetchall()

# ---------- helpers ----------
async def validate_upload(file: UploadFile):

    raw = await file.read()

    if not raw:
        raise HTTPException(
            400,
            f"{file.filename}: Empty file."
        )

    if len(raw) > MAX_FILE_SIZE:
        raise HTTPException(
            413,
            f"{file.filename}: File exceeds 15 MB."
        )

    allowed = {
        ".pdf",
        ".jpg",
        ".jpeg",
        ".png"
    }

    suffix = Path(file.filename or "").suffix.lower()

    if suffix not in allowed:
        raise HTTPException(
            400,
            f"{file.filename}: Unsupported file format."
        )

    return raw

def repair_json(t: str) -> str:
    """Close strings/brackets of truncated model output (stack based)."""
    stack, in_str, esc = [], False, False
    for c in t:
        if in_str:
            esc = (c == "\\" and not esc)
            if c == '"' and not esc: in_str = False
            continue
        if c == '"': in_str = True
        elif c in "{[": stack.append("}" if c == "{" else "]")
        elif c in "}]" and stack: stack.pop()
    t = t.rstrip().rstrip(",")
    return t + ('"' if in_str else "") + "".join(reversed(stack))

# LaTeX commands that start with b/f/n/r/t, which JSON would read as \b \f \n \r \t
_LATEX_CMDS = (
    "begin|beta|bar|binom|boldsymbol|bmatrix|big|bigg|bullet|"
    "frac|forall|flat|"
    "neq|ne|nu|not|notin|nabla|neg|newline|ni|"
    "right|rho|rightarrow|rangle|rceil|rfloor|"
    "text|textbf|textit|times|theta|to|tan|tau|tfrac|therefore|triangle|top|tilde"
)

_ESC_RE = re.compile(
    r'(?P<keep>\\\\|\\"|\\u[0-9a-fA-F]{4})'                    # already valid: leave alone
    r'|(?P<cmd>\\(?=(?:' + _LATEX_CMDS + r')(?![A-Za-z])))'    # \frac, \begin, \times ...
    r'|(?P<bad>\\(?!["\\/bfnrt]|u[0-9a-fA-F]{4}))'             # \( \) \[ \] \vec \sqrt ...
)

def fix_latex_escapes(t: str) -> str:
    """Double single backslashes that are really LaTeX, so json.loads keeps them."""
    return _ESC_RE.sub(lambda m: m.group(0) if m.group("keep") else "\\\\", t)

def parse_json(raw: str):
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
    t = fix_latex_escapes(t)
    try: return json.loads(t)
    except json.JSONDecodeError: return json.loads(repair_json(t))

def prep_image(raw: bytes) -> bytes:
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    s = MAX_SIDE / max(im.size)
    if s < 1: im = im.resize((round(im.width * s), round(im.height * s)), Image.Resampling.LANCZOS)
    b = io.BytesIO(); im.save(b, "JPEG", quality=92); return b.getvalue()


def prep_upload(raw: bytes, filename: str) -> list[bytes]:
    """
    Prepare an uploaded JPG, JPEG, PNG or PDF for VLM processing.

    JPG/JPEG/PNG: returns one processed image.
    PDF: converts each page into a processed image.

    The returned list contains one JPEG image per page.
    """
    suffix = Path(filename or "").suffix.lower()

    # Process image files directly.
    if suffix in {".jpg", ".jpeg", ".png"}:
        try:
            return [prep_image(raw)]
        except Exception as e:
            raise HTTPException(
                400,
                f"{filename}: Unable to read image. {str(e)}"
            )

    # Convert PDF pages into JPEG images.
    if suffix == ".pdf":
        document = None

        try:
            document = pymupdf.open(
                stream=raw,
                filetype="pdf"
            )

            if document.is_encrypted:
                raise HTTPException(
                    400,
                    f"{filename}: Password-protected PDFs are not supported."
                )

            if len(document) == 0:
                raise HTTPException(
                    400,
                    f"{filename}: The PDF contains no pages."
                )

            if len(document) > 30:
                raise HTTPException(
                    400,
                    f"{filename}: Maximum 30 PDF pages per file."
                )

            images = []

            for page in document:
                pix = page.get_pixmap(
                    matrix=pymupdf.Matrix(2, 2),
                    colorspace=pymupdf.csRGB,
                    alpha=False
                )

                page_image = prep_image(pix.tobytes("png"))
                images.append(page_image)

            return images

        except HTTPException:
            raise

        except Exception as e:
            raise HTTPException(
                400,
                f"{filename}: Unable to read PDF. {str(e)}"
            )

        finally:
            if document is not None:
                document.close()

    raise HTTPException(
        400,
        f"{filename}: Unsupported file format. Please upload JPG, JPEG, PNG or PDF."
    )

def data_uri(b: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(b).decode()

async def vlm(system: str, text: str, images: list[str], model: str, max_tokens=16000):
    if model not in ALLOWED_MODELS:
        raise HTTPException(
            400,
            "Selected VLM model is not allowed."
        )
    """One JSON-mode VLM call with key rotation, model fallback and retries."""
    global _ki
    if not KEYS: raise HTTPException(500, "No OPENROUTER_API_KEYS configured")
    content = [{"type": "text", "text": text}] + [{"type": "image_url", "image_url": {"url": u}} for u in images]
    last = ""
    for attempt in range(len(KEYS) * 2 + 1):
        key = KEYS[_ki % len(KEYS)]; _ki += 1
        payload = {"model": model, "temperature": 0, "max_tokens": max_tokens,
                   "response_format": {"type": "json_object"},
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
        try:
            r = await http.post(URL, json=payload, headers={"Authorization": f"Bearer {key}"})
        except httpx.HTTPError as e:
            last = str(e); continue
        if r.status_code in (403, 429, 500, 502, 503, 529):
            last = f"HTTP {r.status_code}"; await asyncio.sleep(min(attempt, 3)); continue
        if r.status_code >= 400: raise HTTPException(502, r.text[:300])
        try: return parse_json(r.json()["choices"][0]["message"]["content"])
        except Exception as e: last = f"bad JSON: {e}"
    raise HTTPException(502, f"VLM failed: {last}")

def key_of(e) -> str:
    f = lambda v: re.sub(r"[\s().]", "", str(v or "")).lower()
    return "|".join(f(e.get(k)) for k in ("question", "part", "subpart"))

def num(v, d=0.0):
    try: return float(v)
    except (TypeError, ValueError): return d

def normalise_scheme(raw) -> dict:
    qs = raw.get("questions") if isinstance(raw, dict) else raw
    merged = {}
    for e in qs or []:
        if not isinstance(e, dict) or not e.get("question"): continue
        marks = {}
        for t in ("M", "A", "Penalty"):
            v = (e.get("marks") or {}).get(t) or []
            v = [v] if isinstance(v, dict) else v
            marks[t] = [{"value": -abs(num(x.get("value"))) if t == "Penalty" else abs(num(x.get("value"), 1)),
                         "evidence": str(x.get("evidence") or "")} for x in v if isinstance(x, dict)]
        k = key_of(e)
        if k in merged:                      # continuation that slipped through: merge, don't drop
            m = merged[k]
            for t in marks:
                have = {i["evidence"] for i in m["marks"][t]}
                m["marks"][t] += [i for i in marks[t] if i["evidence"] not in have]
            m["working"] = (m["working"] + "\n" + str(e.get("working") or "")).strip()
            m["needs_review"] = m["needs_review"] or bool(e.get("needs_review"))
            continue
        merged[k] = {"question": str(e["question"]), "part": str(e.get("part") or ""),
                     "subpart": str(e.get("subpart") or ""), "topic": str(e.get("topic") or "Other"),
                     "answer": str(e.get("answer") or ""), "working": str(e.get("working") or ""),
                     "conditions": str(e.get("conditions") or ""),
                     "needs_review": bool(e.get("needs_review")), "marks": marks}
    return {"questions": list(merged.values())}

def snap_box(gray: np.ndarray, box, slack=6):
    """Tighten a 0-1000 [ymin,xmin,ymax,xmax] box onto nearby ink (never grows >30%)."""
    h, w = gray.shape
    y0, x0, y1, x1 = box[0] / 1000 * h, box[1] / 1000 * w, box[2] / 1000 * h, box[3] / 1000 * w
    sy0, sy1, sx0, sx1 = max(0, int(y0 - 18)), min(h, int(y1 + 18)), max(0, int(x0 - 18)), min(w, int(x1 + 18))
    ink = gray[sy0:sy1, sx0:sx1] < 200
    rows, cols = np.where(ink.any(1))[0], np.where(ink.any(0))[0]
    if len(rows) and len(cols):
        ny0, ny1 = sy0 + max(0, rows[0] - slack), sy0 + rows[-1] + slack
        nx0, nx1 = sx0 + max(0, cols[0] - slack), sx0 + cols[-1] + slack
        if ny1 - ny0 <= (y1 - y0) * 1.3 and nx1 - nx0 <= (x1 - x0) * 1.3:
            y0, y1, x0, x1 = ny0, ny1, nx0, nx1
    return [round(y0 / h * 1000), round(x0 / w * 1000), round(y1 / h * 1000), round(x1 / w * 1000)]

def valid_box(b):
    return isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) and b[2] > b[0] and b[3] > b[1]

def finalise(scheme, out, grays=None) -> dict:
    """Deterministic marking arithmetic: clamp awards to the scheme, apply penalties, total up."""
    got = {key_of(a): a for a in (out.get("answers") or []) if isinstance(a, dict)}
    res, total, possible = [], 0.0, 0.0
    for e in scheme["questions"]:
        a = got.get(key_of(e)) or {}
        comps_in = {(c.get("type"), int(num(c.get("index"), -1))): c for c in (a.get("components") or []) if isinstance(c, dict)}
        comps, qtot, qmax = [], 0.0, 0.0
        for t in ("M", "A", "Penalty"):
            for i, m in enumerate(e["marks"][t]):
                c = comps_in.get((t, i), {})
                v = num(c.get("marks_awarded"))
                awarded = min(max(v, 0), m["value"]) if t != "Penalty" else max(min(v, 0), m["value"])
                box = c.get("box_2d") if valid_box(c.get("box_2d")) else None
                pg = min(max(int(num(c.get("page"), 1)) - 1, 0), len(grays or [0]) - 1)
                if box and grays: box = snap_box(grays[pg], box)
                if t != "Penalty": qmax += m["value"]
                qtot += awarded
                comps.append({"type": t, "index": i, "max": m["value"], "awarded": awarded, "evidence": m["evidence"],
                              "reason": str(c.get("reason") or ""), "box": box})
        qtot = max(0.0, qtot)
        # a penalty only bites on an answer that earned something
        status = "answered" if a and str(a.get("student_answer") or "").strip() else "blank"
        if status == "blank": qtot = 0.0
        total += qtot; possible += qmax
        res.append({"key": key_of(e), "question": e["question"], "part": e["part"], "subpart": e["subpart"],
                    "status": status, "student_answer": str(a.get("student_answer") or ""),
                    "total": qtot, "possible": qmax, "components": comps,
                    "student_label": str(a.get("student_label") or ""), "pages": a.get("pages") or [],
                    "match_confidence": a.get("match_confidence") or "high",
                    "needs_review": bool(a.get("needs_review")), "review_note": str(a.get("review_note") or "")})
    return {"total": total, "possible": possible, "questions": res}

# ---------- prompts (subject neutral) ----------

# ---------- API ----------
app = FastAPI(title="C-Math Web Marker")

auth_api = APIRouter(prefix="/api/auth")

def hash_token(token: str) -> str:

    return hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

@auth_api.post("/register")
def register(
    username: str = Form(...),
    password: str = Form(...),
    invitation_code: str = Form(...)
):
    username = username.strip()

    # Basic input validation
    if not username:
        raise HTTPException(400, "Username cannot be empty.")

    if len(username) > 50:
        raise HTTPException(400, "Username must not exceed 50 characters.")

    if len(password) < 12:
        raise HTTPException(
            400,
            "Password must contain at least 12 characters."
        )

    if len(password) > 128:
        raise HTTPException(
            400,
            "Password must not exceed 128 characters."
        )

    if not invitation_code.strip():
        raise HTTPException(
            400,
            "Invitation code is required."
        )

    # Hash the invitation code before checking the database
    code_hash = hashlib.sha256(
        invitation_code.strip().encode("utf-8")
    ).hexdigest()

    now = datetime.now(timezone.utc)

    with _lock:
        try:
            # Check whether the invitation exists and is valid
            row = db.execute(
                """
                SELECT expires_at, used_at
                FROM invitation_codes
                WHERE code_hash = ?
                """,
                (code_hash,)
            ).fetchone()

            if not row:
                raise HTTPException(
                    403,
                    "Invalid invitation code."
                )

            expires_at, used_at = row

            if used_at is not None:
                raise HTTPException(
                    403,
                    "This invitation code has already been used."
                )

            if datetime.fromisoformat(expires_at) <= now:
                raise HTTPException(
                    403,
                    "This invitation code has expired."
                )

            # Create the tutor account
            tutor_id = str(uuid.uuid4())

            hashed_password = password_hash.hash(password)

            db.execute(
                """
                INSERT INTO tutors (
                    tutor_id,
                    username,
                    password_hash
                )
                VALUES (?, ?, ?)
                """,
                (
                    tutor_id,
                    username,
                    hashed_password
                )
            )

            # Mark the invitation code as used
            db.execute(
                """
                UPDATE invitation_codes
                SET used_at = ?
                WHERE code_hash = ?
                AND used_at IS NULL
                """,
                (
                    now.isoformat(),
                    code_hash
                )
            )

            db.commit()

        except HTTPException:
            db.rollback()
            raise

        except sqlite3.IntegrityError:
            db.rollback()
            raise HTTPException(
                409,
                "This username is already registered."
            )

        except Exception:
            db.rollback()
            raise

    return {
        "message": "Account created successfully. You can now log in."
    }


@auth_api.post("/login")
def login(
    response: Response,
    username: str = Form(...),
    password: str = Form(...)
):

    # Find the tutor account
    rows = sql(
        """
        SELECT tutor_id, password_hash
        FROM tutors
        WHERE username = ?
        AND is_active = 1
        """,
        username.strip()
    )

    if not rows:
        raise HTTPException(
            status_code=401,
            detail="Invalid username or password"
        )

    tutor_id, stored_hash = rows[0]

    # Verify password
    if not password_hash.verify(password, stored_hash):
        raise HTTPException(
            status_code=401,
            detail="Invalid username or password"
        )

    # Generate new session
    token = secrets.token_urlsafe(32)
    token_digest = hash_token(token)

    session_id = str(uuid.uuid4())

    now = datetime.now(timezone.utc)
    expires = now + timedelta(
        hours=SESSION_EXPIRE_HOURS
    )

    # Delete previous sessions belonging to this tutor
    # and create a new session.
    with _lock:

        db.execute("BEGIN IMMEDIATE")

        try:

            db.execute(
                "DELETE FROM sessions WHERE tutor_id = ?",
                (tutor_id,)
            )

            db.execute(
                """
                INSERT INTO sessions (
                    session_id,
                    token_hash,
                    tutor_id,
                    created_at,
                    expires_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    token_digest,
                    tutor_id,
                    now.isoformat(),
                    expires.isoformat()
                )
            )

            db.commit()

        except Exception:

            db.rollback()
            raise

    # Create secure login cookie
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        max_age=SESSION_EXPIRE_HOURS * 3600,
        path="/"
    )

    return {
        "message": "Login successful",
        "username": username
    }


def get_current_session(request: Request):

    token = request.cookies.get(
        SESSION_COOKIE_NAME
    )

    if not token:

        raise HTTPException(
            status_code=401,
            detail="Please log in"
        )

    token_digest = hash_token(token)

    rows = sql(
        """
        SELECT
            s.session_id,
            s.tutor_id,
            s.expires_at,
            t.username
        FROM sessions s
        JOIN tutors t
            ON s.tutor_id = t.tutor_id
        WHERE s.token_hash = ?
        AND t.is_active = 1
        """,
        token_digest
    )

    if not rows:

        raise HTTPException(
            status_code=401,
            detail="Invalid session"
        )

    session_id, tutor_id, expires_at, username = rows[0]

    if datetime.fromisoformat(expires_at) <= datetime.now(timezone.utc):

        delete_session(session_id)

        raise HTTPException(
            status_code=401,
            detail="Session expired"
        )

    return {
        "session_id": session_id,
        "tutor_id": tutor_id,
        "username": username
    }

# Define protected API routes only after get_current_session exists.
api = APIRouter(prefix="/api", dependencies=[Depends(get_current_session)])

# Administrator API routes.
# These use administrator authentication instead of tutor authentication.
admin_api = APIRouter(prefix="/api/admin")

def delete_session(session_id: str):

    with _lock:

        db.execute(
            """
            DELETE FROM sessions
            WHERE session_id = ?
            """,
            (session_id,)
        )

        db.commit()

def cleanup_expired_sessions():

    now = datetime.now(timezone.utc).isoformat()

    with _lock:

        db.execute(
            """
            DELETE FROM sessions
            WHERE expires_at <= ?
            """,
            (now,)
        )

        db.commit()

@app.on_event("startup")
async def startup_cleanup():

    cleanup_expired_sessions()

@api.get("/statistics")
def get_statistics(
    session=Depends(get_current_session)
):

    rows = sql(
        """
        SELECT
            COUNT(*),
            AVG(total_marks),
            AVG(percentage),
            MAX(total_marks),
            MIN(total_marks)
        FROM marking_statistics
        WHERE session_id = ?
        """,
        session["session_id"]
    )

    count, avg_marks, avg_percentage, highest, lowest = rows[0]

    return {
        "scripts_marked": count,
        "average_marks": round(avg_marks or 0, 2),
        "average_percentage": round(avg_percentage or 0, 2),
        "highest_marks": highest or 0,
        "lowest_marks": lowest or 0
    }

@auth_api.post("/logout")
def logout(
    response: Response,
    session=Depends(get_current_session)
):

    delete_session(session["session_id"])

    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax"
    )

    return {
        "message": "Logged out successfully"
    }

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD_HASH = os.getenv("ADMIN_PASSWORD_HASH", "")
ADMIN_SESSION_EXPIRE_HOURS = int(
    os.getenv("ADMIN_SESSION_EXPIRE_HOURS", "8")
)

ADMIN_COOKIE_NAME = "cmath_admin_session"


def hash_admin_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def require_admin(request: Request):
    token = request.cookies.get(ADMIN_COOKIE_NAME)

    if not token:
        raise HTTPException(
            status_code=401,
            detail="Administrator login required."
        )

    token_hash = hash_admin_token(token)

    with _lock:
        session = db.execute("""
            SELECT expires_at
            FROM admin_sessions
            WHERE token_hash = ?
        """, (token_hash,)).fetchone()

    if not session:
        raise HTTPException(
            status_code=401,
            detail="Invalid administrator session."
        )

    expires_at = datetime.fromisoformat(session[0])

    if expires_at <= datetime.now(timezone.utc):
        with _lock:
            db.execute("""
                DELETE FROM admin_sessions
                WHERE token_hash = ?
            """, (token_hash,))
            db.commit()

        raise HTTPException(
            status_code=401,
            detail="Administrator session expired."
        )

    return True


@auth_api.post("/admin/login")
def admin_login(
    response: Response,
    username: str = Form(...),
    password: str = Form(...)
):
    if not ADMIN_PASSWORD_HASH:
        raise HTTPException(
            status_code=500,
            detail="Administrator password has not been configured."
        )

    if not secrets.compare_digest(username, ADMIN_USERNAME):
        raise HTTPException(
            status_code=401,
            detail="Invalid administrator credentials."
        )

    try:
        password_valid = password_hash.verify(
            password,
            ADMIN_PASSWORD_HASH
        )
    except Exception:
        password_valid = False

    if not password_valid:
        raise HTTPException(
            status_code=401,
            detail="Invalid administrator credentials."
        )

    token = secrets.token_urlsafe(32)
    token_hash = hash_admin_token(token)

    now = datetime.now(timezone.utc)
    expires = now + timedelta(
        hours=ADMIN_SESSION_EXPIRE_HOURS
    )

    with _lock:
        db.execute("""
            INSERT INTO admin_sessions (
                token_hash,
                created_at,
                expires_at
            )
            VALUES (?, ?, ?)
        """, (
            token_hash,
            now.isoformat(),
            expires.isoformat()
        ))
        db.commit()

    response.set_cookie(
        key=ADMIN_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        max_age=ADMIN_SESSION_EXPIRE_HOURS * 3600
    )

    return {"message": "Administrator login successful."}


@auth_api.post("/admin/logout")
def admin_logout(
    request: Request,
    response: Response
):
    token = request.cookies.get(ADMIN_COOKIE_NAME)

    if token:
        token_hash = hash_admin_token(token)

        with _lock:
            db.execute("""
                DELETE FROM admin_sessions
                WHERE token_hash = ?
            """, (token_hash,))
            db.commit()

    response.delete_cookie(
        key=ADMIN_COOKIE_NAME,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax"
    )

    return {"message": "Administrator logged out."}


# ============================================================
# ADMINISTRATOR MANAGEMENT ENDPOINTS
# ============================================================

@admin_api.post("/invitations/generate")
def generate_invitation(request: Request):

    require_admin(request)

    # Generate a secure random invitation code.
    code = secrets.token_urlsafe(16)

    # Store only the SHA-256 hash in the database.
    code_hash = hashlib.sha256(
        code.encode("utf-8")
    ).hexdigest()

    now = datetime.now(timezone.utc)
    expires = now + timedelta(days=7)

    with _lock:
        db.execute("""
            INSERT INTO invitation_codes (
                code_hash,
                created_at,
                expires_at,
                used_at
            )
            VALUES (?, ?, ?, NULL)
        """, (
            code_hash,
            now.isoformat(),
            expires.isoformat()
        ))

        db.commit()

    # Return the original code once so the administrator
    # can copy and share it privately.
    return {
        "invitation_code": code,
        "expires_at": expires.isoformat(),
        "message": "Invitation code generated successfully."
    }


@admin_api.get("/tutors")
def get_registered_tutors(request: Request):

    require_admin(request)

    with _lock:
        tutors = db.execute("""
            SELECT
                tutor_id,
                username,
                is_active,
                created_at
            FROM tutors
            ORDER BY created_at DESC
        """).fetchall()

    return [
        {
            "tutor_id": tutor[0],
            "username": tutor[1],
            "is_active": bool(tutor[2]),
            "created_at": tutor[3]
        }
        for tutor in tutors
    ]


@admin_api.post("/tutors/{tutor_id}/deactivate")
def deactivate_tutor(
    tutor_id: str,
    request: Request
):

    require_admin(request)

    with _lock:

        cursor = db.execute("""
            UPDATE tutors
            SET is_active = 0
            WHERE tutor_id = ?
        """, (tutor_id,))

        if cursor.rowcount == 0:
            db.rollback()

            raise HTTPException(
                status_code=404,
                detail="Tutor account not found."
            )

        # Immediately invalidate all existing sessions
        # belonging to this tutor.
        db.execute("""
            DELETE FROM sessions
            WHERE tutor_id = ?
        """, (tutor_id,))

        db.commit()

    return {
        "message": "Tutor account deactivated successfully."
    }


@admin_api.post("/tutors/{tutor_id}/reactivate")
def reactivate_tutor(
    tutor_id: str,
    request: Request
):

    require_admin(request)

    with _lock:

        cursor = db.execute("""
            UPDATE tutors
            SET is_active = 1
            WHERE tutor_id = ?
        """, (tutor_id,))

        if cursor.rowcount == 0:
            db.rollback()

            raise HTTPException(
                status_code=404,
                detail="Tutor account not found."
            )

        db.commit()

    return {
        "message": "Tutor account reactivated successfully."
    }

@app.get("/health")
def health(): return {"ok": True, "keys_configured": bool(KEYS), "models": MODELS}

def load(mid: str, session_id: str) -> dict:

    r = sql(
        """
        SELECT id, name, data
        FROM markschemes
        WHERE id = ?
        AND session_id = ?
        """,
        mid,
        session_id
    )

    if not r:

        raise HTTPException(
            404,
            "Mark scheme not found"
        )

    return {
        "id": r[0][0],
        "name": r[0][1],
        **json.loads(r[0][2])
    }

@api.post("/markschemes")
async def create_scheme(name: str = Form("Untitled"), model: str = Form(...), files: list[UploadFile] = File(...),  session=Depends(get_current_session)):
    if len(files) > MAX_FILES_PER_BATCH:
        raise HTTPException(
            400,
            "Maximum 50 files per upload."
        )
    if not files:
        raise HTTPException(400, "Upload at least one mark scheme JPG or PDF")

    # Convert all uploaded JPG/PDF files into individual page images.
    imgs = []

    for f in files:
        raw_file = await validate_upload(f)
        page_images = prep_upload(raw_file, f.filename or "uploaded-file")
        imgs.extend([data_uri(img) for img in page_images])

    # Send all page images to the VLM.
    raw = await vlm(SYS, build_scheme_prompt(len(imgs)), imgs, model=model)
    scheme = normalise_scheme(raw)

    if not scheme["questions"]:
        raise HTTPException(422, "No questions could be read from the mark scheme files")

    mid = str(uuid.uuid4())
    sql(
        """
        INSERT INTO markschemes (
            id,
            session_id,
            name,
            data
        )
        VALUES (?, ?, ?, ?)
        """,
        mid,
        session["session_id"],
        name,
        json.dumps(scheme)
    )

    return load(
        mid,
        session["session_id"]
    )

@api.get("/markschemes")
def list_schemes(
    session=Depends(get_current_session)
):

    return [
        {
            "id": i,
            "name": n,
            "created_at": c,
            "questions": len(json.loads(d)["questions"])
        }

        for i, n, d, c in sql(
            """
            SELECT id, name, data, created_at
            FROM markschemes
            WHERE session_id = ?
            ORDER BY created_at DESC
            """,
            session["session_id"]
        )
    ]

@api.get("/markschemes/{mid}")
def get_scheme(
    mid: str,
    session=Depends(get_current_session)
):

    return load(
        mid,
        session["session_id"]
    )

@api.put("/markschemes/{mid}")
async def edit_scheme(
    mid: str,
    body: dict,
    session=Depends(get_current_session)
):

    load(mid, session["session_id"])

    scheme = normalise_scheme(body)

    sql(
        """
        UPDATE markschemes
        SET data = ?,
            name = COALESCE(?, name)
        WHERE id = ?
        AND session_id = ?
        """,
        json.dumps(scheme),
        body.get("name"),
        mid,
        session["session_id"]
    )

    return load(
        mid,
        session["session_id"]
    )

@api.delete("/markschemes/{mid}")
def delete_scheme(
    mid: str,
    session=Depends(get_current_session)
):

    load(mid, session["session_id"])

    sql(
        """
        DELETE FROM markschemes
        WHERE id = ?
        AND session_id = ?
        """,
        mid,
        session["session_id"]
    )

    return {"deleted": mid}

VLM_SEMAPHORE = asyncio.Semaphore(5)

@api.post("/grade")
async def grade(
    markscheme_id: str = Form(...),
    model: str = Form(...),
    one_student: bool = Form(False),
    files: list[UploadFile] = File(...),
    session=Depends(get_current_session)
):
    if len(files) > MAX_FILES_PER_BATCH:
        raise HTTPException(
            400,
            "Maximum 50 files per upload."
        )
    scheme = load(markscheme_id, session["session_id"])

    if not files:
        raise HTTPException(
            400,
            "Upload at least one student script."
        )

    # Read uploaded files while preserving their filenames.
    raws = [
        (f.filename or "uploaded-image.jpg", await validate_upload(f))
        for f in files
    ]

    # Determine which uploaded files belong to each student.
    if one_student:
        groups = [("Combined script", raws)]
    else:
        groups = [
            (name, [(name, raw)])
            for name, raw in raws
        ]


    async def one(name, group):
        async with VLM_SEMAPHORE:
            try:
                # Convert each uploaded file into one or more images.
                # PDF files will produce one image per page.
                bs = []

                for filename, raw in group:
                    processed_images = prep_upload(raw, filename)
                    bs.extend(processed_images)

                if not bs:
                    raise HTTPException(
                        400,
                        f"{name}: No readable pages or images found."
                    )

                # Prepare grayscale images for annotation positioning.
                grays = [
                    np.array(
                        Image.open(io.BytesIO(b)).convert("L")
                    )
                    for b in bs
                ]

                # Send all pages belonging to this student to the VLM.
                out = await vlm(
                    SYS,
                    build_grade_prompt(scheme, len(bs)),
                    [data_uri(b) for b in bs],
                    model=model
                )

                # Calculate marks using the existing marking logic.
                marked = finalise(
                    scheme,
                    out if isinstance(out, dict) else {},
                    grays
                )

                pct = (
                    marked["total"] / marked["possible"] * 100
                    if marked["possible"] > 0
                    else 0
                )

                # Store marking statistics.
                sql(
                    """
                    INSERT INTO marking_statistics (
                        statistic_id,
                        session_id,
                        filename,
                        total_marks,
                        possible_marks,
                        percentage
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    str(uuid.uuid4()),
                    session["session_id"],
                    name,
                    marked["total"],
                    marked["possible"],
                    pct
                )

                return {
                    "filename": name,
                    "ok": True,
                    **marked
                }

            except HTTPException as e:
                return {
                    "filename": name,
                    "ok": False,
                    "error": e.detail
                }

            except Exception as e:
                return {
                    "filename": name,
                    "ok": False,
                    "error": f"{type(e).__name__}: {e}"
                }

    results = await asyncio.gather(
        *[one(name, group) for name, group in groups]
    )

    return {
        "markscheme_id": markscheme_id,
        "results": results
    }

# Register authentication routes
app.include_router(auth_api)

# Register administrator routes separately
app.include_router(admin_api)

# Register tutor routes that require tutor authentication
app.include_router(api)

@app.on_event("shutdown")
async def shutdown_http_client():
    await http.aclose()
