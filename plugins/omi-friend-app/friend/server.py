"""The web service Omi calls."""

import hmac
import json
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from friend.omi import verify_signature
from friend.store import WEB_PREFIX, Store
from friend.worker import Worker

logger = logging.getLogger(__name__)

MAX_BODY = 1_000_000
MAX_MESSAGE = 4000
PAGE = Path(__file__).parent / 'web' / 'index.html'
PAGE_HEADERS = {
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
    'Content-Security-Policy': (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
}


def _iso(value: Any) -> str:
    """Trim to milliseconds; the source format has nanoseconds, which not every browser reads."""
    return re.sub(r'(\.\d{3})\d+', r'\1', str(value or ''))


def graph(store: Store) -> Dict[str, Any]:
    """The memory map, without the embeddings."""
    nodes = [
        {
            'id': m['id'],
            'text': m['description'],
            'created': _iso(m.get('dateCreated')),
            'used': int(m.get('useCount', 0)),
            'events': [
                {'text': e.get('textData', ''), 'at': _iso(e.get('dateOccured'))} for e in m.get('relatedEvents', [])
            ],
        }
        for m in store.memories()
    ]
    edges = [[c['fromId'], c['toId'], c['connectionType']] for c in store.connections()]
    return {'name': store.name, 'created': _iso(store.get('dateCreated')), 'nodes': nodes, 'edges': edges}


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


def create_app(
    store: Store, worker: Worker, *, uid: str, token: str, view_token: str = '', start_worker: bool = True
) -> FastAPI:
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

    def owner(request: Request, response: Response) -> None:
        """The private page: off until a view token is set, then required on every read and write."""
        given = request.headers.get('Authorization', '')
        if not view_token or not hmac.compare_digest(given.encode(), f'Bearer {view_token}'.encode()):
            raise HTTPException(status_code=401)
        response.headers['Cache-Control'] = 'no-store'

    @app.get('/')
    def page() -> HTMLResponse:
        """Holds no data itself; it reads the token from the URL fragment, which is never sent here."""
        return HTMLResponse(PAGE.read_text(encoding='utf-8'), headers=PAGE_HEADERS)

    @app.get('/api/graph')
    def memory_map(request: Request, response: Response) -> Dict[str, Any]:
        owner(request, response)
        return graph(store)

    @app.get('/api/chat')
    def history(request: Request, response: Response) -> Dict[str, Any]:
        owner(request, response)
        messages = [
            {'mine': bool(e.get('isUserMessage')), 'text': e['textData'], 'at': _iso(e.get('dateOccured'))}
            for _, e in store.events(200)
            if str(e.get('textData', '')).strip()
        ]
        return {'name': store.name, 'messages': messages, 'waiting': store.waiting()}

    @app.post('/api/chat')
    async def say(request: Request, response: Response) -> Dict[str, bool]:
        owner(request, response)
        message = _parse(await _body(request))
        text = str(message.get('text', '')).strip() if isinstance(message, dict) else ''
        if not text or len(text) > MAX_MESSAGE:
            raise HTTPException(status_code=400, detail='text is required, up to 4000 characters')
        store.queue_prompt(f'{WEB_PREFIX}{uuid.uuid4()}', text)
        worker.wake.set()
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
            store.set('last_activity', time.time())
        # An empty answer: a "message" field here would make Omi push it as a notification.
        return {}

    return app
