"""Generate a one-time tutor invitation code."""

import hashlib
import secrets

from datetime import datetime, timedelta, timezone

from app import db, _lock

# Generate a secure random invitation code
invitation_code = secrets.token_urlsafe(16)

# Store only its SHA-256 hash
code_hash = hashlib.sha256(
    invitation_code.encode("utf-8")
).hexdigest()

# Invitation expires after 7 days
now = datetime.now(timezone.utc)
expires = now + timedelta(days=7)

with _lock:
    db.execute(
        """
        INSERT INTO invitation_codes (
            code_hash,
            created_at,
            expires_at,
            used_at
        )
        VALUES (?, ?, ?, NULL)
        """,
        (
            code_hash,
            now.isoformat(),
            expires.isoformat()
        )
    )

    db.commit()

print("\nTutor invitation code generated successfully!")
print("-----------------------------------------------")
print(invitation_code)
print("-----------------------------------------------")
print("Expiry:", expires.isoformat())
print("Share this code privately with the authorised tutor.")
print("The code can only be used once.")
