"""Report credentials bound to one owner and run across worker restarts."""

import base64
import hashlib
import hmac
import json
import re

from cryptography.fernet import Fernet

from .run_files import REPORT

KEY_NAME = "SILICONFLOW_API_KEY"


def contains_credential(text):
    return bool(
        re.search(r"SILICONFLOW_API_KEY\s*[:=：]\s*\S|\bsk-[A-Za-z0-9_-]{12,}", text, re.IGNORECASE)
    )


def credential_requested(row):
    data = row["data"]
    return (
        row["state"] == "waiting_user"
        and REPORT in data["skills"]
        and data.get("preflight")
        and data.get("reason") in {"consent", "credential"}
        and not data.get("credential_available")
    )


def run_cipher(secret, row):
    context = json.dumps(["super-agent/report-credential/v1", row["owner"], row["id"]]).encode()
    key = hmac.digest(secret.encode(), context, hashlib.sha256)
    return Fernet(base64.urlsafe_b64encode(key))
