
"""Run the FastAPI backend and Streamlit frontend."""

import subprocess
import sys
import time
import os

backend = subprocess.Popen([
    sys.executable,
    "-m",
    "uvicorn",
    "app:app",
    "--host",
    "127.0.0.1",
    "--port",
    "8000"
])

time.sleep(2)

try:

    subprocess.run([
        sys.executable,
        "-m",
        "streamlit",
        "run",
        "streamlit_app.py",
        "--server.port",
        "8501"
    ])

finally:

    backend.terminate()
    backend.wait()
