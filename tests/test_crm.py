"""Tests for keepword.crm — HubSpot and Attio read + write-back.

Every test uses a fake HTTP transport with recorded fixture payloads.
No live accounts, no network.
"""
from __future__ import annotations

import json

import pytest

from keepword.crm import (
    AttioClient,
    CrmError,
    HubSpotClient,
    crm_status,
    person_context,
)
from keepword.models import Promise, Todo
from keepword.store import Store


class FakeTransport:
    """Records calls; answers from canned (method, url-substring) routes."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.routes: list[tuple] = []

    def add(self, method, url_contains, status, payload):
        self.routes.append((method, url_contains, status, payload))

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        for m, needle, status, payload in self.routes:
            if m == method and needle in url:
                return status, json.dumps(payload).encode("utf-8")
        return 404, json.dumps({"error": f"no route for {method} {url}"}).encode()

    def bodies(self, method=None):
        return [json.loads((b or b"{}").decode("utf-8"))
                for m, _u, _h, b in self.calls
                if method is None or m == method]


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "store.json")
    s.todos["t1"] = Todo(id="t1", title="Send proposal to Ana",
                         owed_by="Ana Sharma")
    s.promises["p1"] = Promise(id="p1", text="Ana will send the contract",
                               promisor="Ana Sharma", due="2026-12-20")
    return s


# ------------------------------------------------------------------ HubSpot
HS_CONTACT = {"id": "101", "properties": {
    "firstname": "Ana", "lastname": "Sharma",
    "email": "ana@example.com", "phone": "+91 99999", "company": "Acme"}}
HS_DEAL = {"id": "201", "properties": {
    "dealname": "Acme renewal", "amount": "50000",
    "dealstage": "presentationscheduled", "pipeline": "default",
    "closedate": "2027-01-15"}}


def _hubspot(transport):
    return HubSpotClient(token="hs-token", request_fn=transport)


def test_hubspot_search_contacts():
    transport = FakeTransport()
    transport.add("POST", "/contacts/search", 200, {"results": [HS_CONTACT]})
    client = _hubspot(transport)
    assert client.configured()
    contacts = client.search_contacts("Ana")
    assert len(contacts) == 1
    contact = contacts[0]
    assert contact.full_name == "Ana Sharma"
    assert contact.email == "ana@example.com"
    assert contact.company == "Acme"
    assert contact.source == "hubspot"
    headers = transport.calls[0][2]
    assert headers["Authorization"] == "Bearer hs-token"


def test_hubspot_get_contact_deals():
    transport = FakeTransport()
    transport.add("GET", "/contacts/101/associations/deals", 200,
                  {"results": [{"id": "201", "type": "deal_to_contact"}]})
    transport.add("GET", "/deals/201", 200, HS_DEAL)
    client = _hubspot(transport)
    deals = client.get_contact_deals("101")
    assert len(deals) == 1
    deal = deals[0]
    assert deal.name == "Acme renewal"
    assert deal.amount == 50000.0
    assert deal.stage == "Presentation scheduled"  # friendly stage name
    assert deal.close_date == "2027-01-15"
    assert deal.source == "hubspot"


def test_hubspot_create_and_update_contact():
    transport = FakeTransport()
    transport.add("POST", "/objects/contacts", 201, HS_CONTACT)
    transport.add("PATCH", "/objects/contacts/101", 200, HS_CONTACT)
    client = _hubspot(transport)
    created = client.create_contact("Ana", "Sharma", "ana@example.com",
                                    company="Acme")
    assert created.id == "101"
    body = transport.bodies("POST")[0]
    assert body["properties"]["email"] == "ana@example.com"
    updated = client.update_contact("101", phone="+91 88888")
    assert updated.id == "101"
    patch_body = transport.bodies("PATCH")[0]
    assert patch_body["properties"] == {"phone": "+91 88888"}


def test_hubspot_create_and_update_deal():
    transport = FakeTransport()
    transport.add("POST", "/objects/deals", 201, HS_DEAL)
    transport.add("PATCH", "/objects/deals/201", 200, HS_DEAL)
    client = _hubspot(transport)
    created = client.create_deal("Acme renewal", amount=50000,
                                 stage="presentationscheduled",
                                 contact_id="101")
    assert created.id == "201"
    body = transport.bodies("POST")[0]
    assert body["properties"]["dealname"] == "Acme renewal"
    assert body["properties"]["amount"] == "50000"
    assert body["associations"][0]["to"]["id"] == "101"
    updated = client.update_deal("201", dealstage="closedwon")
    assert updated.id == "201"
    assert transport.bodies("PATCH")[0]["properties"] == {
        "dealstage": "closedwon"}


def test_hubspot_error_is_crm_error():
    transport = FakeTransport()
    transport.add("POST", "/contacts/search", 401,
                  {"status": "error", "message": "Unauthorized"})
    client = _hubspot(transport)
    with pytest.raises(CrmError, match="HTTP 401"):
        client.search_contacts("Ana")


def test_hubspot_unconfigured(monkeypatch):
    monkeypatch.delenv("KEEPWORD_HUBSPOT_TOKEN", raising=False)
    client = HubSpotClient()
    assert not client.configured()
    with pytest.raises(CrmError, match="KEEPWORD_HUBSPOT_TOKEN"):
        client.search_contacts("Ana")


# -------------------------------------------------------------------- Attio
ATTIO_PERSON = {"id": {"record_id": "rec_1"}, "values": {
    "name": [{"first_name": "Ana", "last_name": "Sharma",
              "full_name": "Ana Sharma"}],
    "email_addresses": [{"email_address": "ana@example.com"}],
    "phone_numbers": [{"original_phone_number": "+91 99999"}],
}}
ATTIO_DEAL = {"id": {"record_id": "deal_1"}, "values": {
    "name": [{"value": "Acme renewal"}],
    "value": [{"value": 50000, "currency_code": "USD"}],
    "stage": [{"status": "negotiation"}],
    "associated_people": [{"target_record_id": "rec_1"}],
}}


def _attio(transport):
    return AttioClient(token="attio-token", request_fn=transport)


def test_attio_search_people_matches_client_side():
    transport = FakeTransport()
    other = {"id": {"record_id": "rec_2"}, "values": {
        "name": [{"first_name": "Ben", "last_name": "Roy",
                  "full_name": "Ben Roy"}],
        "email_addresses": [{"email_address": "ben@example.com"}],
    }}
    transport.add("POST", "/objects/people/records/query", 200,
                  {"data": [ATTIO_PERSON, other]})
    client = _attio(transport)
    assert client.configured()
    people = client.search_people("ana")
    assert len(people) == 1
    assert people[0].full_name == "Ana Sharma"
    assert people[0].email == "ana@example.com"
    assert people[0].source == "attio"
    assert client.search_people("nobody") == []


def test_attio_get_person_deals():
    transport = FakeTransport()
    transport.add("POST", "/objects/deals/records/query", 200,
                  {"data": [ATTIO_DEAL]})
    client = _attio(transport)
    deals = client.get_person_deals("rec_1")
    assert len(deals) == 1
    assert deals[0].name == "Acme renewal"
    assert deals[0].amount == 50000.0
    assert deals[0].stage == "negotiation"
    assert client.get_person_deals("rec_other") == []


def test_attio_create_and_update_person():
    transport = FakeTransport()
    transport.add("POST", "/objects/people/records", 201,
                  {"data": ATTIO_PERSON})
    transport.add("PATCH", "/objects/people/records/rec_1", 200,
                  {"data": ATTIO_PERSON})
    client = _attio(transport)
    created = client.create_person("Ana", "Sharma", "ana@example.com")
    assert created.id == "rec_1"
    body = transport.bodies("POST")[0]
    assert body["data"]["values"]["email_addresses"] == ["ana@example.com"]
    assert body["data"]["values"]["name"] == [{
        "first_name": "Ana", "last_name": "Sharma",
        "full_name": "Ana Sharma"}]
    updated = client.update_person("rec_1", phone="+91 88888")
    assert updated.id == "rec_1"
    patch_body = transport.bodies("PATCH")[0]
    assert patch_body["data"]["values"]["phone_numbers"] == [
        {"original_phone_number": "+91 88888"}]


def test_attio_create_and_update_deal():
    transport = FakeTransport()
    transport.add("POST", "/objects/deals/records", 201,
                  {"data": ATTIO_DEAL})
    transport.add("PATCH", "/objects/deals/records/deal_1", 200,
                  {"data": ATTIO_DEAL})
    client = _attio(transport)
    created = client.create_deal("Acme renewal", amount=50000,
                                 person_record_id="rec_1")
    assert created.id == "deal_1"
    body = transport.bodies("POST")[0]
    assert body["data"]["values"]["name"] == ["Acme renewal"]
    assert body["data"]["values"]["value"] == [50000]
    assert body["data"]["values"]["associated_people"] == [
        {"target_record_id": "rec_1"}]
    updated = client.update_deal("deal_1", stage="closed_won")
    assert updated.id == "deal_1"
    assert transport.bodies("PATCH")[0]["data"]["values"]["stage"] == [
        {"status": "closed_won"}]


def test_attio_unconfigured(monkeypatch):
    monkeypatch.delenv("KEEPWORD_ATTIO_TOKEN", raising=False)
    client = AttioClient()
    assert not client.configured()
    with pytest.raises(CrmError, match="KEEPWORD_ATTIO_TOKEN"):
        client.search_people("Ana")


# ------------------------------------------------------------ person_context
def test_person_context_links_crm_and_store(store):
    hs = FakeTransport()
    hs.add("POST", "/contacts/search", 200, {"results": [HS_CONTACT]})
    hs.add("GET", "/contacts/101/associations/deals", 200,
           {"results": [{"id": "201"}]})
    hs.add("GET", "/deals/201", 200, HS_DEAL)
    at = FakeTransport()
    at.add("POST", "/objects/people/records/query", 200,
           {"data": [ATTIO_PERSON]})
    at.add("POST", "/objects/deals/records/query", 200,
           {"data": [ATTIO_DEAL]})
    ctx = person_context(store, "Ana",
                         hubspot=_hubspot(hs), attio=_attio(at))
    assert ctx["name"] == "Ana"
    assert ctx["sources"] == ["hubspot", "attio"]
    assert len(ctx["contacts"]) == 2
    assert {c["source"] for c in ctx["contacts"]} == {"hubspot", "attio"}
    assert len(ctx["deals"]) == 2
    assert {d["name"] for d in ctx["deals"]} == {"Acme renewal"}
    assert [t["title"] for t in ctx["todos"]] == ["Send proposal to Ana"]
    assert len(ctx["promises"]) == 1
    assert ctx["promises"][0]["promisor"] == "Ana Sharma"
    assert ctx["notes"] == []


def test_person_context_unconfigured_crms_are_notes_not_errors(store, monkeypatch):
    monkeypatch.delenv("KEEPWORD_HUBSPOT_TOKEN", raising=False)
    monkeypatch.delenv("KEEPWORD_ATTIO_TOKEN", raising=False)
    ctx = person_context(store, "Ana")
    assert ctx["contacts"] == []
    assert ctx["deals"] == []
    assert ctx["sources"] == []
    assert len(ctx["todos"]) == 1  # local store still works
    assert any("HubSpot not configured" in n for n in ctx["notes"])
    assert any("Attio not configured" in n for n in ctx["notes"])


def test_person_context_crm_failure_is_noted(store):
    hs = FakeTransport()
    hs.add("POST", "/contacts/search", 500, {"error": "boom"})
    ctx = person_context(store, "Ana", hubspot=_hubspot(hs),
                         attio=AttioClient(token="", request_fn=FakeTransport()))
    assert ctx["contacts"] == []
    assert any("HubSpot lookup failed" in n for n in ctx["notes"])
    assert len(ctx["todos"]) == 1


def test_crm_status(monkeypatch):
    monkeypatch.delenv("KEEPWORD_HUBSPOT_TOKEN", raising=False)
    monkeypatch.delenv("KEEPWORD_ATTIO_TOKEN", raising=False)
    assert crm_status() == {"hubspot": False, "attio": False}
    assert crm_status(HubSpotClient(token="x"), AttioClient(token="y")) == {
        "hubspot": True, "attio": True}
