import hashlib
import hmac
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from receptionist import whatsapp_inbound as wi

SECRET = "s3cret"
OWNER = "919876543210"


def body(sender=OWNER, text="kal dukaan band", mid="m1"):
    return json.dumps({"entry": [{"changes": [{"value": {"messages": [{"id": mid, "from": sender, "type": "text", "text": {"body": text}}]}}]}]}).encode()


def sig(raw, secret=SECRET):
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("WHATSAPP_APP_SECRET", SECRET)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "vt")
    monkeypatch.setenv("OWNER_PHONE", "+919876543210")
    wi._seen.clear()
    handled = []

    async def fake(msg):
        handled.append(msg)

    monkeypatch.setattr(wi, "_handle", fake)
    app = FastAPI()
    app.include_router(wi.router)
    c = TestClient(app)
    c.handled = handled
    return c


def test_verify_handshake(client):
    ok = client.get("/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "vt", "hub.challenge": "123"})
    assert ok.text == "123"
    assert client.get("/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "bad", "hub.challenge": "1"}).status_code == 403


def test_bad_or_missing_signature_refused(client):
    raw = body()
    assert client.post("/whatsapp/webhook", content=raw, headers={"X-Hub-Signature-256": sig(raw, "other")}).status_code == 403
    assert client.post("/whatsapp/webhook", content=raw).status_code == 403
    assert client.handled == []


def test_no_secret_configured_refuses_everything(client, monkeypatch):
    monkeypatch.delenv("WHATSAPP_APP_SECRET")
    raw = body()
    assert client.post("/whatsapp/webhook", content=raw, headers={"X-Hub-Signature-256": sig(raw, "")}).status_code == 403


def test_signed_message_handled_once(client):
    raw = body()
    for _ in range(2):  # Meta retry
        assert client.post("/whatsapp/webhook", content=raw, headers={"X-Hub-Signature-256": sig(raw)}).status_code == 200
    assert len(client.handled) == 1


def test_owner_check(monkeypatch):
    monkeypatch.setenv("OWNER_PHONE", "+919876543210")
    assert wi._is_owner(OWNER) and not wi._is_owner("919999999999") and not wi._is_owner("")
