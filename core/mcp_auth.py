# core/mcp_auth.py
import os
import time
import requests
import logging

log = logging.getLogger("DeepgramARI-RT")

SERVICE_DID = os.getenv("SERVICE_DID", "+34843722387")

class SecretiaMCPAuth:
    def __init__(self, call_session):
        self.call_session = call_session

    def _normalize_phone(self, tel: str) -> str:
        t = (tel or "").strip()
        if t.startswith("+34"):
            return t[3:]
        if t.startswith("00"):
            return t[2:]
        if t.startswith("+"):
            return t[1:]
        return t

    def refresh_if_needed(self):
        now = time.time()
        if (
            getattr(self.call_session, "mcp_access_token", None)
            and now < self.call_session.mcp_token_expires_at - 30
        ):
            return self.call_session.mcp_access_token

        called = getattr(self.call_session, "called", None)
        organization_phone = called if called and called != "unknown" else SERVICE_DID
        payload = {
            "organization_phone": self._normalize_phone(organization_phone),
            "client_phone": self._normalize_phone(self.call_session.caller),
        }
        log.info("🔑 refreshing MCP token with payload: %s", payload)

        resp = requests.post(
            "https://app.secretia.es/api/n8n/client-lookup",
            headers={"X-N8N-Api-Key": self.call_session.mcp_lookup_api_key},
            json=payload,
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()

        token = data["token"]["access_token"]
        self.call_session.mcp_access_token = token
        self.call_session.mcp_token_expires_at = now + int(data["token"].get("expires_in", 300))
        self.call_session.mcp_commoner = data.get("commoner")
        self.call_session.mcp_tickets = data.get("tickets", [])
        return token

    def auth_flow(self, request):
        self.refresh_if_needed()
        request.headers["Authorization"] = f"Bearer {self.call_session.mcp_access_token}"
        yield request
