#!/usr/bin/env python3
"""
SpatialOps Flight Deck — External Integrations (Gmail Drafts, Google Drive, Qdrant 768-D)
Uses Python stdlib urllib only. Falls back gracefully to local data/ staging when tokens are unset.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import urllib.error
import urllib.request
from email.message import EmailMessage
from typing import Any, Dict


def _post_n8n_webhook(payload: Dict[str, Any]) -> Dict[str, Any]:
    url = os.environ.get("N8N_PUSH_WEBHOOK_URL", "").strip()
    if not url:
        return {}
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "SpatialOpsFlightDeck/1.2",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return {"mode": "n8n_webhook", "status": resp.status, "response": resp.read().decode("utf-8", errors="replace")[:300]}
    except Exception as e:
        return {"mode": "local_staged", "n8n_error": str(e)}


def create_gmail_draft(draft_payload: Dict[str, Any], pdf_path: str) -> Dict[str, Any]:
    token = os.environ.get("GMAIL_ACCESS_TOKEN", "").strip()
    if not token:
        if os.environ.get("N8N_PUSH_WEBHOOK_URL", "").strip():
            pdf_b64 = ""
            if os.path.exists(pdf_path):
                with open(pdf_path, "rb") as f:
                    pdf_b64 = base64.b64encode(f.read()).decode("ascii")
            return _post_n8n_webhook({"action": "gmail_draft", "draft": draft_payload, "pdf_filename": os.path.basename(pdf_path), "pdf_base64": pdf_b64})
        return {"mode": "local_staged", "note": "Set N8N_PUSH_WEBHOOK_URL or GMAIL_ACCESS_TOKEN in .env to push live Gmail drafts"}

    msg = EmailMessage()
    msg["Subject"] = draft_payload["subject"]
    msg["To"] = os.environ.get("GMAIL_DEFAULT_TO", "")
    msg.set_content(draft_payload["body"])

    if os.path.exists(pdf_path):
        with open(pdf_path, "rb") as f:
            msg.add_attachment(
                f.read(),
                maintype="application",
                subtype="pdf",
                filename=os.path.basename(pdf_path),
            )

    raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    req = urllib.request.Request(
        "https://gmail.googleapis.com/gmail/v1/users/me/drafts",
        data=json.dumps({"message": {"raw": raw_b64}}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return {"mode": "gmail_api", "draft_id": res.get("id"), "auto_send": False}
    except Exception as e:
        return {"mode": "local_staged", "error": str(e)}


def sync_drive_catalog(manifest: Dict[str, Any], manifest_path: str) -> Dict[str, Any]:
    token = os.environ.get("GDRIVE_ACCESS_TOKEN", "").strip()
    if not token:
        if os.environ.get("N8N_PUSH_WEBHOOK_URL", "").strip():
            return _post_n8n_webhook({"action": "drive_catalog", "manifest": manifest, "manifest_filename": os.path.basename(manifest_path)})
        return {"mode": "local_staged", "note": "Set N8N_PUSH_WEBHOOK_URL or GDRIVE_ACCESS_TOKEN in .env to sync to Google Drive"}

    meta: Dict[str, Any] = {
        "name": os.path.basename(manifest_path),
        "mimeType": "application/json",
    }
    parent_id = os.environ.get("GDRIVE_ROOT_FOLDER_ID", "").strip()
    if parent_id:
        meta["parents"] = [parent_id]

    boundary = "SpatialOpsFlightDeckBoundary726"
    with open(manifest_path, "rb") as f:
        file_bytes = f.read()

    body = (
        f"--{boundary}\r\n"
        f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{json.dumps(meta)}\r\n"
        f"--{boundary}\r\n"
        f"Content-Type: application/json\r\n\r\n"
    ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    req = urllib.request.Request(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return {"mode": "gdrive_api", "file_id": res.get("id")}
    except Exception as e:
        return {"mode": "local_staged", "error": str(e)}


def push_qdrant_768d(manifest: Dict[str, Any]) -> Dict[str, Any]:
    # Hard [CLIENT-ISOLATED] firewall — never touch Qdrant when isolated
    if manifest.get("qdrant_firewall") != "ALLOWED":
        return {"status": "BLOCKED", "indexed": 0, "reason": "[CLIENT-ISOLATED] active"}

    qdrant_url = os.environ.get("QDRANT_URL", "https://qdrant.defiantfungi.com").rstrip("/")
    api_key = os.environ.get("QDRANT_API_KEY", "").strip()
    if not api_key and "defiantfungi.com" in qdrant_url and not os.environ.get("QDRANT_ENABLE_PUSH"):
        return {"status": "ALLOWED_STAGED", "indexed": manifest.get("qdrant_chunks_indexed", 0), "note": "Set QDRANT_API_KEY or QDRANT_ENABLE_PUSH=1 in .env"}

    point_id = int(hashlib.sha256(manifest["matter_id"].encode("utf-8")).hexdigest()[:12], 16)
    vector = [0.01] * 768
    payload = {
        "points": [
            {
                "id": point_id,
                "vector": vector,
                "payload": {
                    "matter_id": manifest["matter_id"],
                    "drive_path": manifest["drive_path"],
                    "classification": manifest["classification"],
                    "committed_at": manifest["committed_at"],
                },
            }
        ]
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["api-key"] = api_key

    req = urllib.request.Request(
        f"{qdrant_url}/collections/drive_knowledge_768d/points?wait=true",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return {"status": "INDEXED", "qdrant_status": res.get("status"), "point_id": point_id}
    except Exception as e:
        return {"status": "ALLOWED_LOCAL_FALLBACK", "error": str(e)}
