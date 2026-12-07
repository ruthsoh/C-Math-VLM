"""Create a tutor account. Run with: python create_tutor.py"""
from getpass import getpass
import sqlite3
import uuid

from app import DB_PATH, password_hash, sql

username = input("Enter tutor username: ").strip()
password = getpass("Enter tutor password (minimum 12 characters): ")
confirm = getpass("Confirm password: ")

if not username:
    raise SystemExit("Username cannot be empty.")
if len(password) < 12:
    raise SystemExit("Password must contain at least 12 characters.")
if password != confirm:
    raise SystemExit("Passwords do not match.")

try:
    sql(
        "INSERT INTO tutors (tutor_id, username, password_hash) VALUES (?, ?, ?)",
        str(uuid.uuid4()), username, password_hash.hash(password)
    )
    print(f"Tutor account '{username}' created successfully.")
except sqlite3.IntegrityError:
    raise SystemExit("That username already exists.")
