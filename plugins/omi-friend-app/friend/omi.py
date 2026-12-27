"""The three things this service asks of hosted Omi, and the check on what Omi sends it."""

import hashlib
import hmac
import time
from typing import Any, Dict, List

import httpx

SIGNATURE_MAX_AGE = 300


def verify_signature(secret: str, header: str, body: bytes) -> bool:
    try:
        parts = dict(part.split('=', 1) for part in header.split(','))
        timestamp = int(parts['t'])
        expected = hmac.new(secret.encode(), f'{timestamp}.'.encode() + body, hashlib.sha256).hexdigest()
        return abs(time.time() - timestamp) <= SIGNATURE_MAX_AGE and hmac.compare_digest(expected, parts['v1'])
    except (KeyError, ValueError, TypeError):
        return False


class Omi:
    def __init__(self, *, uid: str, app_id: str, app_key: str, agent_key: str, base_url: str = 'https://api.omi.me'):
        self.uid = uid
        self.app_id = app_id
        self._app_key = app_key
        self._agent_key = agent_key
        self._http = httpx.Client(base_url=base_url, timeout=20.0)

    def post_message(self, text: str) -> int:
        """Put a message from the friend in the Omi chat. Returns the HTTP status; 429 means wait."""
        response = self._http.post(
            '/v1/integrations/notification',
            headers={'Authorization': f'Bearer {self._app_key}'},
            json={'aid': self.app_id, 'uid': self.uid, 'message': text},
        )
        return response.status_code

    def _agent(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        headers = {'Authorization': f'Bearer {self._agent_key}'}
        response = self._http.request(method, f'/v1/mcp/voice-inbox{path}', headers=headers, **kwargs)
        response.raise_for_status()
        return response.json()

    def use_webhook(self, url: str) -> Dict[str, Any]:
        """Send pendant button presses to ``url``. The reply holds the signing secret, shown once."""
        return self._agent('PUT', '/config', json={'mode': 'webhook', 'webhook_url': url})

    def test_webhook(self) -> Dict[str, Any]:
        return self._agent('POST', '/test')

    def pending_prompts(self) -> List[Dict[str, Any]]:
        return self._agent('GET', '', params={'status': 'pending', 'limit': 50})['items']

    def ack(self, prompt_id: str) -> None:
        self._agent('POST', f'/{prompt_id}/ack')
