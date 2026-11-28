"""Texts and calls through the Mac: only the owner, only approved, numbers passed safely, everything logged."""
from __future__ import annotations

import pytest

import echolink.app as A
from echolink.macphone import MacPhone, PhoneError, dialable
from tests.test_echolink import Phone, env, link_phone, sign_in  # noqa: F401


def test_dialable():
    assert dialable("(503) 555-1234") == "+15555550100"
    assert dialable("1-555-555-0100") == "+15555550100"
    assert dialable("+44 20 7946 0958") == "+442079460958"
    with pytest.raises(PhoneError):
        dialable("12")


class FakeOsa:
    def __init__(self, history="no"):
        self.calls = []
        self.history = history

    def __call__(self, lang, script, *args, timeout=30):
        self.calls.append((lang, args))
        if "participants of c" in script:
            return self.history
        return args[2] if len(args) > 2 else "[]"


def test_text_passes_number_and_words_as_arguments_and_logs(tmp_path):
    osa = FakeOsa()
    p = MacPhone(tmp_path, runner=osa)
    rec = p.text("owner", "the loved one", "503 555 1234", 'Hi "love" & end tell -- do shell script "rm"')
    assert rec["ok"] and rec["how"] == "sms" and rec["number"] == "+15555550100"
    lang, args = osa.calls[-1]
    assert args == ("+15555550100", 'Hi "love" & end tell -- do shell script "rm"', "sms")
    assert p.history("owner")[0]["text"].startswith("Hi")
    assert (tmp_path / "owner" / "outbox.jsonl").stat().st_mode & 0o077 == 0


def test_text_uses_imessage_when_they_already_chat_that_way(tmp_path):
    p = MacPhone(tmp_path, runner=FakeOsa(history="yes"))
    assert p.text("owner", "the loved one", "5035551234", "hi")["how"] == "imessage"


def test_empty_text_refused(tmp_path):
    with pytest.raises(PhoneError):
        MacPhone(tmp_path, runner=FakeOsa()).text("owner", "the loved one", "5035551234", "  ")


def test_call_opens_tel_link(tmp_path):
    opened = []
    p = MacPhone(tmp_path, runner=FakeOsa(), opener=opened.append)
    assert p.call("owner", "the loved one", "(503) 555-1234")["ok"]
    assert opened == ["tel:+15555550100"]


def test_endpoints_owner_only_and_need_approval(env, monkeypatch):  # noqa: F811
    link, _clock, pub, _admin = env
    sent = []
    monkeypatch.setattr(A.MacPhone, "text", lambda self, u, n, num, t: sent.append((u, n, num, t)) or {"ok": True})
    monkeypatch.setattr(A.MacPhone, "call", lambda self, u, n, num: sent.append((u, n, num)) or {"ok": True})
    loved_one, owner = Phone("Pixel 8a"), Phone("onn 11")
    lt = sign_in(pub, loved_one, link_phone(link, pub, loved_one, user="loved_one")).json()["session"]
    bt = sign_in(pub, owner, link_phone(link, pub, owner, user="owner")).json()["session"]
    body = {"name": "the loved one", "number": "5035551234", "text": "hi", "approved": True}
    assert pub.post("/v1/phone/text", json=body, headers={"Authorization": f"Bearer {lt}"}).status_code == 403
    assert pub.post("/v1/phone/text", json={**body, "approved": False},
                    headers={"Authorization": f"Bearer {bt}"}).status_code == 400
    assert pub.post("/v1/phone/text", json=body, headers={"Authorization": f"Bearer {bt}"}).status_code == 200
    assert pub.post("/v1/phone/call", json=body, headers={"Authorization": f"Bearer {bt}"}).status_code == 200
    assert pub.post("/v1/phone/call", json={}, headers={"Authorization": "Bearer nope"}).status_code in (401, 403)
    assert sent == [("owner", "the loved one", "5035551234", "hi"), ("owner", "the loved one", "5035551234")]


def test_contact_and_texting_requests_never_go_to_the_web():
    from core.controller import classify, phone_request
    for t in ("Search my contacts for Laurie and send her a text", "Look up the loved one in my contacts",
              "send a text to the loved one saying hi", "Text the loved one I'm on my way", "Call Riley Ortiz"):
        assert phone_request(t) and classify(t).kind == "chat", t
    for t in ("look up the weather", "search for pizza places online"):
        assert not phone_request(t) and classify(t).kind == "research", t


def test_dictated_text_keeps_owners_words_but_tell_is_relayed():
    from core.errands import dictated
    relay = [{"kind": "text", "to": "the loved one", "body": "Hey the loved one, this is Echo, the owner's assistant. the owner wanted me to say dinner is at six."}]
    assert dictated("send a text to the loved one saying dinner is at six", [dict(relay[0])])[0]["body"] == "Dinner is at six."
    assert dictated("Send the loved one a text that says I'll be late and remind me at 5 to call Mike",
                    [dict(relay[0]), {"kind": "reminder", "body": "Call Mike"}])[0]["body"] == "I'll be late."
    assert dictated("Tell the loved one that I love her", [dict(relay[0])])[0]["body"].startswith("Hey the loved one, this is Echo")


def test_introduction_text_greets_by_first_name():
    from core.errands import first_name_greeting
    out = first_name_greeting([{"kind": "text", "to": "Riley Ortiz", "body": "Hello Riley Ortiz, this is Echo, the owner's assistant."}])
    assert out[0]["body"] == "Hello Riley, this is Echo, the owner's assistant."


def test_lookup_picks_the_number_most_sites_agree_on():
    from types import SimpleNamespace as H
    from echolink.lookup import find_number, query_for
    assert query_for("Walmart pharmacy") == "Walmart pharmacy Riverside, KY phone number"
    assert query_for("Pizza Hut in Union City TN") == "Pizza Hut in Union City TN phone number"
    hits = [H(title="Walmart Pharmacy - Riverside", url="https://a.com/x", snippet="Call 555-555-0100 today"),
            H(title="Other", url="https://b.com/y", snippet="Tel: (270) 472-9802 or (270) 472-1426"),
            H(title="Corporate", url="https://c.com", snippet="1-555-555-0100")]
    r = find_number("walmart pharmacy", search=lambda q, limit: hits, read=lambda u: "")
    assert r["best"]["number"] == "(270) 472-9802" and r["best"]["source"] == "a.com"
    assert r["best"]["name"] == "Walmart Pharmacy"
