"""Read-only-first CRM: HubSpot and Attio contacts and deals.

Clean-room code, written for this project. No Bond code, text, or assets.

Both CRMs are read through their public APIs over ``urllib`` (stdlib
only). Tokens come from environment variables only and are never stored
in the repo.

Free by default, bring-your-own-key for paid tiers
-----------------------------------------------
Both CRMs include full API access on their free plans, so the read
helpers — and the write-back helpers below — work free out of the box
with the user's own free account:

- HubSpot (free CRM, up to 1,000 contacts / 2 users): contacts and
  deals CRUD are core free-CRM features, included in the API on every
  plan (100 req / 10 s on Free/Starter). Paid-only on the user's own
  paid HubSpot account: custom objects (Enterprise), sequences and
  workflows (Sales/Service Hub Pro+), sensitive-data scopes
  (Enterprise). This module never touches those.
- Attio (free plan: 3 seats, 3 objects, 50,000 records): records CRUD
  is included on every plan (100 reads / s, 25 writes / s). Paid-only
  on the user's own Pro account: Call Intelligence, sequences,
  advanced permissions, formula attributes; the SQL interface is
  Enterprise-only. This module never touches those.

Write-back is therefore implemented for both CRMs (create/update
contact and deal) — it works on a free account, and it activates
automatically with the user's own token. Nothing here buys anything
or stores a key.

Safety
------
CRM calls are reads unless the caller explicitly calls a ``create_*``
or ``update_*`` method. ``person_context`` — the helper meeting prep
uses — only reads. As with everything in Keepword, anything that
changes someone else's system should go through the approval gate
(see ``approval.py``) before a write-back method is called.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Optional

__all__ = [
    "CrmError",
    "Contact",
    "Deal",
    "HubSpotClient",
    "AttioClient",
    "person_context",
    "crm_status",
]


class CrmError(ValueError):
    """Raised when a CRM call fails (bad credentials, bad config, or
    the remote API returned an error)."""


# ------------------------------------------------------------------ models
@dataclass
class Contact:
    """One CRM contact, in Keepword terms."""

    id: str
    first_name: str = ""
    last_name: str = ""
    email: str = ""
    phone: str = ""
    company: str = ""
    url: str = ""
    source: str = ""  # "hubspot" / "attio"

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    def to_dict(self) -> dict:
        return {
            "id": self.id, "first_name": self.first_name,
            "last_name": self.last_name, "email": self.email,
            "phone": self.phone, "company": self.company,
            "url": self.url, "source": self.source,
            "full_name": self.full_name,
        }


@dataclass
class Deal:
    """One CRM deal, in Keepword terms."""

    id: str
    name: str = ""
    amount: Optional[float] = None
    stage: str = ""
    pipeline: str = ""
    close_date: str = ""
    url: str = ""
    source: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.name, "amount": self.amount,
            "stage": self.stage, "pipeline": self.pipeline,
            "close_date": self.close_date, "url": self.url,
            "source": self.source,
        }


# -------------------------------------------------------------- transport
def _default_request(method: str, url: str, headers: dict,
                     body: Optional[bytes]) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise CrmError(f"Network error reaching {url}: {exc}") from exc


class _BaseClient:
    """Shared request plumbing. ``request_fn`` is injectable so tests
    can use a fake transport — no test ever touches the network."""

    def __init__(self, request_fn=None):
        self.request_fn = request_fn or _default_request

    def _request(self, service: str, method: str, url: str,
                 headers: Optional[dict] = None,
                 body: Optional[dict] = None) -> dict | list:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = dict(headers or {})
        if data is not None:
            hdrs.setdefault("Content-Type", "application/json")
        status, raw = self.request_fn(method, url, hdrs, data)
        if status >= 400:
            detail = raw.decode("utf-8", "replace")[:300] if raw else ""
            raise CrmError(
                f"{service} API error: {method} {url} returned "
                f"HTTP {status} {detail}")
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {"_raw": raw.decode("utf-8", "replace")}


# ----------------------------------------------------------------- HubSpot
class HubSpotClient(_BaseClient):
    """HubSpot CRM — ``https://api.hubapi.com``.

    Credentials: ``KEEPWORD_HUBSPOT_TOKEN`` — a private-app access
    token (Settings > Integrations > Private Apps; scopes
    ``crm.objects.contacts.read``, ``crm.objects.deals.read`` for
    reads, plus ``...write`` for write-back), sent as
    ``Authorization: Bearer <token>``.

    Uses the ``/crm/v3/`` paths, which HubSpot keeps supported until
    September 2027; the newer date-versioned paths (``/crm/objects/
    2026-09/...``) carry the same contracts. Contacts and deals CRUD
    are free-CRM features — write-back works on a free account.
    """

    BASE = "https://api.hubapi.com"
    CONTACT_PROPS = ["firstname", "lastname", "email", "phone", "company"]
    DEAL_PROPS = ["dealname", "amount", "dealstage", "pipeline", "closedate"]
    # HubSpot's default deal pipeline stage values.
    STAGES = {
        "appointmentscheduled": "Appointment scheduled",
        "qualifiedtobuy": "Qualified to buy",
        "presentationscheduled": "Presentation scheduled",
        "decisionmakerboughtin": "Decision maker bought in",
        "contractsent": "Contract sent",
        "closedwon": "Closed won",
        "closedlost": "Closed lost",
    }

    def __init__(self, token: Optional[str] = None, request_fn=None):
        super().__init__(request_fn)
        self.token = token or os.environ.get("KEEPWORD_HUBSPOT_TOKEN", "")

    def configured(self) -> bool:
        return bool(self.token)

    def _headers(self) -> dict:
        if not self.token:
            raise CrmError(
                "HubSpot is not configured: set KEEPWORD_HUBSPOT_TOKEN "
                "(a private-app access token).")
        return {"Authorization": "Bearer " + self.token}

    def _contact_from(self, data: dict) -> Contact:
        props = data.get("properties", {}) or {}
        return Contact(
            id=str(data.get("id", "")),
            first_name=props.get("firstname", "") or "",
            last_name=props.get("lastname", "") or "",
            email=props.get("email", "") or "",
            phone=props.get("phone", "") or "",
            company=props.get("company", "") or "",
            url=(f"https://app.hubspot.com/contacts/{data.get('id', '')}"
                 if data.get("id") else ""),
            source="hubspot",
        )

    def _deal_from(self, data: dict) -> Deal:
        props = data.get("properties", {}) or {}
        amount = props.get("amount")
        try:
            amount = float(amount) if amount not in (None, "") else None
        except (TypeError, ValueError):
            amount = None
        stage = props.get("dealstage", "") or ""
        return Deal(
            id=str(data.get("id", "")),
            name=props.get("dealname", "") or "",
            amount=amount,
            stage=self.STAGES.get(stage, stage),
            pipeline=props.get("pipeline", "") or "",
            close_date=(props.get("closedate", "") or "")[:10],
            url=(f"https://app.hubspot.com/sales/deals/{data.get('id', '')}"
                 if data.get("id") else ""),
            source="hubspot",
        )

    # ------------------------------------------------------------ reads
    def search_contacts(self, query: str, limit: int = 10) -> list[Contact]:
        """Search contacts by name/email. HubSpot's search API is
        limited to 5 req / s per account — call it sparingly."""
        data = self._request(
            "HubSpot", "POST", f"{self.BASE}/crm/v3/objects/contacts/search",
            self._headers(),
            {"query": query, "properties": self.CONTACT_PROPS,
             "limit": max(1, min(limit, 200))})
        if not isinstance(data, dict):
            return []
        return [self._contact_from(r) for r in data.get("results", [])]

    def list_contacts(self, limit: int = 20) -> list[Contact]:
        params = {"properties": ",".join(self.CONTACT_PROPS),
                  "limit": str(max(1, min(limit, 100)))}
        data = self._request(
            "HubSpot", "GET",
            f"{self.BASE}/crm/v3/objects/contacts?"
            + urllib.parse.urlencode(params), self._headers())
        if not isinstance(data, dict):
            return []
        return [self._contact_from(r) for r in data.get("results", [])]

    def get_contact(self, contact_id: str) -> Optional[Contact]:
        data = self._request(
            "HubSpot", "GET",
            f"{self.BASE}/crm/v3/objects/contacts/{contact_id}?"
            + urllib.parse.urlencode(
                {"properties": ",".join(self.CONTACT_PROPS)}),
            self._headers())
        if not isinstance(data, dict) or "id" not in data:
            return None
        return self._contact_from(data)

    def get_contact_deals(self, contact_id: str) -> list[Deal]:
        """Deals associated with a contact (via the v3 associations
        API, then one read per deal)."""
        data = self._request(
            "HubSpot", "GET",
            f"{self.BASE}/crm/v3/objects/contacts/{contact_id}"
            "/associations/deals", self._headers())
        deals: list[Deal] = []
        if isinstance(data, dict):
            for assoc in data.get("results", []):
                deal_id = assoc.get("id")
                if not deal_id:
                    continue
                deal_data = self._request(
                    "HubSpot", "GET",
                    f"{self.BASE}/crm/v3/objects/deals/{deal_id}?"
                    + urllib.parse.urlencode(
                        {"properties": ",".join(self.DEAL_PROPS)}),
                    self._headers())
                if isinstance(deal_data, dict) and "id" in deal_data:
                    deals.append(self._deal_from(deal_data))
        return deals

    # --------------------------------------------------------- write-back
    def create_contact(self, first_name: str = "", last_name: str = "",
                       email: str = "", phone: str = "",
                       company: str = "") -> Contact:
        """Create a contact. Free-CRM feature — works on a free
        account with a token that has ``crm.objects.contacts.write``."""
        properties = {"firstname": first_name, "lastname": last_name,
                      "email": email, "phone": phone, "company": company}
        properties = {k: v for k, v in properties.items() if v}
        data = self._request(
            "HubSpot", "POST", f"{self.BASE}/crm/v3/objects/contacts",
            self._headers(), {"properties": properties})
        if not isinstance(data, dict) or "id" not in data:
            raise CrmError("HubSpot create contact returned no id.")
        return self._contact_from(data)

    def update_contact(self, contact_id: str, **properties) -> Contact:
        """Update a contact's properties (firstname, lastname, email,
        phone, company, ...)."""
        allowed = {"firstname", "lastname", "email", "phone", "company"}
        props = {k: v for k, v in properties.items()
                 if k in allowed and v != ""}
        data = self._request(
            "HubSpot", "PATCH",
            f"{self.BASE}/crm/v3/objects/contacts/{contact_id}",
            self._headers(), {"properties": props})
        if not isinstance(data, dict) or "id" not in data:
            raise CrmError("HubSpot update contact returned no id.")
        return self._contact_from(data)

    def create_deal(self, name: str, amount: Optional[float] = None,
                    stage: str = "", close_date: str = "",
                    contact_id: str = "") -> Deal:
        """Create a deal, optionally associated with a contact.
        ``stage`` is a HubSpot dealstage value (see ``STAGES``);
        ``close_date`` is an ISO date."""
        properties: dict = {"dealname": name}
        if amount is not None:
            properties["amount"] = str(amount)
        if stage:
            properties["dealstage"] = stage
        if close_date:
            properties["closedate"] = close_date
        body: dict = {"properties": properties}
        if contact_id:
            body["associations"] = [{
                "to": {"id": contact_id},
                "types": [{"associationCategory": "HUBSPOT_DEFINED",
                           "associationTypeId": 4}],
            }]
        data = self._request(
            "HubSpot", "POST", f"{self.BASE}/crm/v3/objects/deals",
            self._headers(), body)
        if not isinstance(data, dict) or "id" not in data:
            raise CrmError("HubSpot create deal returned no id.")
        return self._deal_from(data)

    def update_deal(self, deal_id: str, **properties) -> Deal:
        """Update a deal (dealname, amount, dealstage, pipeline,
        closedate)."""
        allowed = {"dealname", "amount", "dealstage", "pipeline", "closedate"}
        props = {k: (str(v) if k == "amount" else v)
                 for k, v in properties.items()
                 if k in allowed and v not in ("", None)}
        data = self._request(
            "HubSpot", "PATCH",
            f"{self.BASE}/crm/v3/objects/deals/{deal_id}",
            self._headers(), {"properties": props})
        if not isinstance(data, dict) or "id" not in data:
            raise CrmError("HubSpot update deal returned no id.")
        return self._deal_from(data)


# ------------------------------------------------------------------- Attio
class AttioClient(_BaseClient):
    """Attio CRM — ``https://api.attio.com/v2``.

    Credentials: ``KEEPWORD_ATTIO_TOKEN`` — a workspace access token
    (Settings > Developers > Access tokens, scopes
    ``record_permission:read`` for reads, ``record_permission:read-write``
    for write-back), sent as ``Authorization: Bearer <token>``.

    Record values are keyed by attribute slug and always arrays:
    ``email_addresses`` takes plain email strings,
    ``name`` takes ``{"first_name", "last_name", "full_name"}`` objects,
    text/number attributes take plain values. Attribute slugs differ
    between workspaces — the standard people/deals slugs used here are
    Attio's defaults. Records CRUD is included on every plan including
    Free (100 reads / s, 25 writes / s); Call Intelligence, sequences
    and advanced permissions need the user's own Pro account.
    """

    BASE = "https://api.attio.com/v2"

    def __init__(self, token: Optional[str] = None, request_fn=None):
        super().__init__(request_fn)
        self.token = token or os.environ.get("KEEPWORD_ATTIO_TOKEN", "")

    def configured(self) -> bool:
        return bool(self.token)

    def _headers(self) -> dict:
        if not self.token:
            raise CrmError(
                "Attio is not configured: set KEEPWORD_ATTIO_TOKEN "
                "(a workspace access token).")
        return {"Authorization": "Bearer " + self.token}

    @staticmethod
    def _record_id(data: dict) -> str:
        ident = data.get("id", {}) or {}
        return str(ident.get("record_id", "") or data.get("id", ""))

    @staticmethod
    def _first(values: dict, slug: str):
        """First value of an attribute, unwrapped from its list."""
        items = values.get(slug) or []
        return items[0] if items else None

    @staticmethod
    def _scalar(value):
        """Pull the plain value out of an Attio attribute entry."""
        if isinstance(value, dict):
            for key in ("value", "status", "option", "title", "email_address",
                        "full_name", "original_phone_number"):
                if value.get(key) is not None:
                    return value[key]
            return ""
        return value

    def _person_from(self, data: dict) -> Contact:
        values = data.get("values", {}) or {}
        name = self._first(values, "name") or {}
        if not isinstance(name, dict):
            name = {"full_name": str(name)}
        emails = values.get("email_addresses") or []
        email = ""
        if emails:
            email = self._scalar(emails[0]) or ""
        phones = values.get("phone_numbers") or []
        phone = self._scalar(phones[0]) if phones else ""
        company = ""
        companies = values.get("company") or []
        if companies:
            target = companies[0] if isinstance(companies[0], dict) else {}
            company = str(target.get("target_record_id", "") or "")
        record_id = self._record_id(data)
        return Contact(
            id=record_id,
            first_name=name.get("first_name", "") or "",
            last_name=name.get("last_name", "") or "",
            email=email or "",
            phone=str(phone or ""),
            company=company,
            url=(f"https://app.attio.com/person/{record_id}"
                 if record_id else ""),
            source="attio",
        )

    def _deal_from(self, data: dict) -> Deal:
        values = data.get("values", {}) or {}
        amount = self._scalar(self._first(values, "value"))
        try:
            amount = float(amount) if amount not in (None, "") else None
        except (TypeError, ValueError):
            amount = None
        stage = self._scalar(self._first(values, "stage")) or ""
        record_id = self._record_id(data)
        return Deal(
            id=record_id,
            name=str(self._scalar(self._first(values, "name")) or ""),
            amount=amount,
            stage=str(stage),
            close_date=str(
                self._scalar(self._first(values, "close_date")) or "")[:10],
            url=(f"https://app.attio.com/deal/{record_id}"
                 if record_id else ""),
            source="attio",
        )

    def _query(self, object_slug: str, limit: int = 100) -> list[dict]:
        data = self._request(
            "Attio", "POST",
            f"{self.BASE}/objects/{object_slug}/records/query",
            self._headers(), {"limit": max(1, min(limit, 100))})
        if not isinstance(data, dict):
            return []
        return data.get("data", []) or []

    # ------------------------------------------------------------ reads
    def search_people(self, query: str, limit: int = 10) -> list[Contact]:
        """Find people whose name or email contains ``query``.

        Matches client-side over the first 100 people records, so the
        search does not depend on filter syntax that varies between
        workspaces — fine for a personal CRM, and honest about it."""
        q = query.strip().lower()
        matches: list[Contact] = []
        for record in self._query("people", limit=100):
            person = self._person_from(record)
            haystack = f"{person.full_name} {person.email}".lower()
            if q in haystack:
                matches.append(person)
                if len(matches) >= limit:
                    break
        return matches

    def list_people(self, limit: int = 20) -> list[Contact]:
        return [self._person_from(r)
                for r in self._query("people", limit=limit)]

    def get_person(self, record_id: str) -> Optional[Contact]:
        data = self._request(
            "Attio", "GET",
            f"{self.BASE}/objects/people/records/{record_id}",
            self._headers())
        if not isinstance(data, dict) or "data" not in data:
            return None
        return self._person_from(data["data"])

    def get_person_deals(self, record_id: str) -> list[Deal]:
        """Deals linked to a person (matched client-side on the deal's
        ``associated_people`` record references)."""
        deals: list[Deal] = []
        for record in self._query("deals", limit=100):
            values = record.get("values", {}) or {}
            people = values.get("associated_people") or []
            linked = any(
                isinstance(p, dict)
                and p.get("target_record_id") == record_id
                for p in people)
            if linked:
                deals.append(self._deal_from(record))
        return deals

    # --------------------------------------------------------- write-back
    def create_person(self, first_name: str = "", last_name: str = "",
                      email: str = "", phone: str = "") -> Contact:
        """Create a person. Works on a free account with a token that
        has ``record_permission:read-write``."""
        values: dict = {}
        if email:
            values["email_addresses"] = [email]
        if first_name or last_name:
            values["name"] = [{
                "first_name": first_name, "last_name": last_name,
                "full_name": f"{first_name} {last_name}".strip()}]
        if phone:
            values["phone_numbers"] = [{"original_phone_number": phone}]
        data = self._request(
            "Attio", "POST", f"{self.BASE}/objects/people/records",
            self._headers(), {"data": {"values": values}})
        if not isinstance(data, dict) or "data" not in data:
            raise CrmError("Attio create person returned no record.")
        return self._person_from(data["data"])

    def update_person(self, record_id: str, first_name: str = "",
                      last_name: str = "", email: str = "",
                      phone: str = "") -> Contact:
        """Update a person (PATCH — only the given values change)."""
        values: dict = {}
        if email:
            values["email_addresses"] = [email]
        if first_name or last_name:
            values["name"] = [{
                "first_name": first_name, "last_name": last_name,
                "full_name": f"{first_name} {last_name}".strip()}]
        if phone:
            values["phone_numbers"] = [{"original_phone_number": phone}]
        data = self._request(
            "Attio", "PATCH",
            f"{self.BASE}/objects/people/records/{record_id}",
            self._headers(), {"data": {"values": values}})
        if not isinstance(data, dict) or "data" not in data:
            raise CrmError("Attio update person returned no record.")
        return self._person_from(data["data"])

    def create_deal(self, name: str, amount: Optional[float] = None,
                    person_record_id: str = "") -> Deal:
        """Create a deal, optionally linked to a person record."""
        values: dict = {"name": [name]}
        if amount is not None:
            values["value"] = [amount]
        if person_record_id:
            values["associated_people"] = [
                {"target_record_id": person_record_id}]
        data = self._request(
            "Attio", "POST", f"{self.BASE}/objects/deals/records",
            self._headers(), {"data": {"values": values}})
        if not isinstance(data, dict) or "data" not in data:
            raise CrmError("Attio create deal returned no record.")
        return self._deal_from(data["data"])

    def update_deal(self, record_id: str, name: str = "",
                    amount: Optional[float] = None,
                    stage: str = "") -> Deal:
        """Update a deal. ``stage`` is the workspace's status option
        for the deal's stage attribute, passed verbatim — Attio status
        values are workspace-specific, so if the API rejects it, the
        error names the bad value."""
        values: dict = {}
        if name:
            values["name"] = [name]
        if amount is not None:
            values["value"] = [amount]
        if stage:
            values["stage"] = [{"status": stage}]
        data = self._request(
            "Attio", "PATCH",
            f"{self.BASE}/objects/deals/records/{record_id}",
            self._headers(), {"data": {"values": values}})
        if not isinstance(data, dict) or "data" not in data:
            raise CrmError("Attio update deal returned no record.")
        return self._deal_from(data["data"])


# --------------------------------------------------------- person context
def crm_status(hubspot: Optional[HubSpotClient] = None,
               attio: Optional[AttioClient] = None) -> dict:
    """Which CRMs are configured (token present)."""
    hubspot = hubspot if hubspot is not None else HubSpotClient()
    attio = attio if attio is not None else AttioClient()
    return {"hubspot": hubspot.configured(), "attio": attio.configured()}


def person_context(store, name: str,
                   hubspot: Optional[HubSpotClient] = None,
                   attio: Optional[AttioClient] = None) -> dict:
    """Everything Keepword knows about one person, for meeting prep.

    Links a CRM contact and their deals (HubSpot and/or Attio, when
    configured) to the people already in the local store — matching
    to-dos and promises that mention them. Read-only: it never writes
    to any CRM. A CRM that is unconfigured or errors is skipped, and
    the reason is recorded in ``notes`` instead of failing the call.

    Returns ``{"name", "contacts", "deals", "todos", "promises",
    "sources", "notes"}`` — contacts/deals are plain dicts with a
    ``source`` key (``"hubspot"`` / ``"attio"``).
    """
    hubspot = hubspot if hubspot is not None else HubSpotClient()
    attio = attio if attio is not None else AttioClient()
    contacts: list[dict] = []
    deals: list[dict] = []
    sources: list[str] = []
    notes: list[str] = []

    if hubspot.configured():
        sources.append("hubspot")
        try:
            found = hubspot.search_contacts(name)
            for contact in found:
                contacts.append(contact.to_dict())
                deals.extend(d.to_dict()
                             for d in hubspot.get_contact_deals(contact.id))
        except CrmError as exc:
            notes.append(f"HubSpot lookup failed: {exc}")
    else:
        notes.append("HubSpot not configured (set KEEPWORD_HUBSPOT_TOKEN).")

    if attio.configured():
        sources.append("attio")
        try:
            found = attio.search_people(name)
            for person in found:
                contacts.append(person.to_dict())
                deals.extend(d.to_dict()
                             for d in attio.get_person_deals(person.id))
        except CrmError as exc:
            notes.append(f"Attio lookup failed: {exc}")
    else:
        notes.append("Attio not configured (set KEEPWORD_ATTIO_TOKEN).")

    needle = name.strip().lower()
    todos = [{
        "id": t.id, "title": t.title, "due": t.due,
        "status": t.status.value, "priority": t.priority.value,
    } for t in store.search_todos(name)]
    promises = [{
        "id": p.id, "text": p.text, "promisor": p.promisor,
        "promisee": p.promisee, "due": p.due, "fulfilled": p.fulfilled,
    } for p in store.promises.values()
        if needle in (p.promisor or "").lower()
        or needle in (p.promisee or "").lower()]

    return {
        "name": name,
        "contacts": contacts,
        "deals": deals,
        "todos": todos,
        "promises": promises,
        "sources": sources,
        "notes": notes,
    }
