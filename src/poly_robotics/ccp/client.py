"""One registered client's side of CCP's connector protocol 0.3, over loopback HTTP.

Contract: schemas/connector/v0 in the CCP repository. Nothing here grants anything:
a session is access to the host, not permission to act.
"""

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..contract import CapabilityRef

PROTOCOL_VERSION = "0.3"
DEFAULT_URL = "http://127.0.0.1:7340/ccp/connector"
MAX_RESPONSE_BYTES = 1024 * 1024

Channel = Callable[[bytes], bytes]


class ConnectorError(RuntimeError):
    """The host refused, or could not be used. code is short and safe to show."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Credential:
    client_id: str
    secret: str = field(repr=False)


def load_credential(path: Path) -> Credential:
    """Read a credential file the host wrote for one client."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        client_id, secret = data["clientId"], data["credential"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ConnectorError("credential_file_not_usable") from None
    if not (isinstance(client_id, str) and client_id and isinstance(secret, str) and secret):
        raise ConnectorError("credential_file_not_usable")
    return Credential(client_id, secret)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any) -> None:
        return None


def http_channel(url: str = DEFAULT_URL, timeout: float = 5) -> Channel:
    """A channel to a host on this computer. Any other address is refused."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "::1") or parts.username is not None:
        raise ConnectorError("only_a_host_on_this_computer_is_allowed")
    # No proxy and no redirect: either could carry the credential off this computer.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def send(message: bytes) -> bytes:
        request = urllib.request.Request(url, message, {"Content-Type": "application/json"}, method="POST")
        try:
            with opener.open(request, timeout=timeout) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            error.close()
            raise ConnectorError("transport_refused") from None
        except (OSError, http.client.HTTPException):
            raise ConnectorError("host_unreachable") from None
        if len(body) > MAX_RESPONSE_BYTES:
            raise ConnectorError("unexpected_response")
        return body
    return send


class ConnectorClient:
    def __init__(self, channel: Channel, credential: Credential) -> None:
        self._channel = channel
        self._credential = credential
        self._token: str | None = None

    @property
    def client_id(self) -> str:
        return self._credential.client_id

    @property
    def has_session(self) -> bool:
        return self._token is not None

    def mode(self) -> str:
        return self._result("host.health", key="mode", kind_of=str)

    def open_session(self, declared: Iterable[CapabilityRef] = ()) -> None:
        """Sign in and declare what is available now. Replaces this client's earlier session.

        Refuses a host that is not in mock mode, before sending the credential.
        """
        if self.mode() != "mock":
            raise ConnectorError("host_is_not_in_mock_mode")
        body: dict[str, Any] = {"clientId": self._credential.client_id, "credential": self._credential.secret}
        capabilities = [_reference(c) for c in declared]
        if capabilities:
            body["declaredCapabilities"] = capabilities
        self._token = None
        self._token = self._result("session.open", body, key="sessionToken", kind_of=str)

    def heartbeat(self) -> None:
        self._result("session.heartbeat", session=True)

    def close_session(self) -> None:
        if self._token is not None:
            try:
                self._result("session.close", session=True)
            finally:
                self._token = None

    def discover(self) -> tuple[CapabilityRef, ...]:
        """What CCP says is offered now, within this client's scope. Unverified claims."""
        found = self._result("capability.discover", session=True, key="capabilities", kind_of=list)
        try:
            return tuple(CapabilityRef(c["id"], c["version"]) for c in found)
        except (KeyError, TypeError):
            raise ConnectorError("unexpected_response") from None

    def invoke(self, capability: CapabilityRef, operation: str, inputs: dict[str, Any],
               grant_id: str, decision_id: str) -> dict[str, Any]:
        """Ask CCP to run an operation. Citing a grant or decision does not make it exist."""
        return self._result("capability.invoke", {
            "capability": _reference(capability), "operation": operation, "inputs": inputs,
            "authority": [{"referenceClass": "canonical", "kind": "Authority", "id": grant_id}],
            "policyDecisions": [{"referenceClass": "canonical", "kind": "PolicyDecision", "id": decision_id}],
        }, session=True)

    def _result(self, kind: str, body: dict[str, Any] | None = None, *, session: bool = False,
                key: str | None = None, kind_of: type = object) -> Any:
        message: dict[str, Any] = {"protocolVersion": PROTOCOL_VERSION, "requestId": str(uuid.uuid4()), "kind": kind}
        if session:
            if self._token is None:
                raise ConnectorError("no_session")
            message["sessionToken"] = self._token
        if body is not None:
            message["body"] = body
        try:
            answer = json.loads(self._channel(json.dumps(message).encode()))
        except ValueError:
            raise ConnectorError("unexpected_response") from None
        if not isinstance(answer, dict) or answer.get("requestId") != message["requestId"]:
            raise ConnectorError("unexpected_response")
        if answer.get("status") == "error":
            error = answer.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            if code == "session_invalid":
                self._token = None
            raise ConnectorError(code if isinstance(code, str) else "unexpected_response")
        result = answer.get("result")
        if answer.get("status") != "ok" or answer.get("kind") != kind or not isinstance(result, dict):
            raise ConnectorError("unexpected_response")
        if key is None:
            return result
        if not isinstance(result.get(key), kind_of):
            raise ConnectorError("unexpected_response")
        return result[key]


def _reference(capability: CapabilityRef) -> dict[str, str]:
    return {"referenceClass": "canonical", "kind": "Capability", "id": capability.id, "version": capability.version}
