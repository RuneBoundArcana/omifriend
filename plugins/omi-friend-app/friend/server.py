"""The web service Omi calls."""

import hmac
import json
import logging
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Request

from friend.omi import verify_signature
from friend.store import Store
from friend.worker import Worker

logger = logging.getLogger(__name__)

MAX_BODY = 1_000_000


async def _body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY:
            raise HTTPException(status_code=413)
    return bytes(body)


def _parse(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail='Body is not JSON')


def create_app(store: Store, worker: Worker, *, uid: str, token: str, start_worker: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if start_worker:
            worker.start()
        yield
        if start_worker:
            worker.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get('/healthz')
    def healthz() -> Dict[str, bool]:
        return {'ok': True}

    @app.get('/.well-known/omi-tools.json')
    def manifest() -> Dict[str, Any]:
        """Lets the friend's messages into the Omi main chat, where button presses are saved."""
        return {'tools': [], 'chat_messages': {'enabled': True, 'target': 'main', 'notify': True}}

    @app.post('/webhook/voice')
    async def voice(request: Request) -> Dict[str, bool]:
        """A pendant button press. Signed by Omi."""
        body = await _body(request)
        secret: Optional[str] = store.get('webhook_secret')
        if not secret or not verify_signature(secret, request.headers.get('X-Omi-Signature', ''), body):
            raise HTTPException(status_code=401)
        event = _parse(body)
        if not isinstance(event, dict):
            raise HTTPException(status_code=400, detail='Body must be an object')
        if event.get('is_test'):
            logger.info('test press received')
            return {'ok': True}
        if not event.get('id') or not str(event.get('text', '')).strip():
            raise HTTPException(status_code=400, detail='id and text are required')
        store.queue_prompt(str(event['id']), str(event['text']))  # Saved before we answer 200.
        worker.wake.set()
        return {'ok': True}

    @app.post('/webhook/transcript')
    async def transcript(request: Request) -> Dict[str, Any]:
        """Live transcript segments. Omi does not sign these, so the URL carries a secret token."""
        given = request.query_params.get('token', '')
        if not token or not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(status_code=401)
        if request.query_params.get('uid') != uid:
            raise HTTPException(status_code=403)
        payload = _parse(await _body(request))
        segments = payload.get('segments', []) if isinstance(payload, dict) else payload
        for segment in segments if isinstance(segments, list) else []:
            text = str(segment.get('text', '')).strip() if isinstance(segment, dict) else ''
            if not text:
                continue
            who = (
                'User' if segment.get('is_user') else segment.get('speaker_name') or segment.get('speaker') or 'Someone'
            )
            key = str(segment.get('id') or f'{segment.get("start")}:{who}:{text}')
            store.hear(key, f'{who}: {text}')
        # An empty answer: a "message" field here would make Omi push it as a notification.
        return {}

    return app
