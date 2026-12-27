import hashlib
import hmac
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from friend.brain import Brain, BrainError
from friend.recall import recall
from friend.server import create_app
from friend.store import Store
from friend.worker import Worker, in_quiet_hours

STATE = {
    'userId': 'u',
    'friendName': 'Pip',
    'totalChatEventCount': '8',
    'interiority': 'I am curious.',
    'memoryState': {
        'elements': [
            {'id': 'a', 'description': 'My user adopted a cat named Miso', 'useCount': '3', 'embeddingInt8': 'AAAA'},
            {'id': 'b', 'description': 'My user dislikes early meetings'},
        ],
        'connections': [{'fromId': 'a', 'toId': 'b', 'connectionType': 'CONNECTION_TYPE_SAME_TOPIC'}],
    },
    'activeChatEvents': [{'index': '7', 'chatEvent': {'textData': 'Hello!', 'dateOccured': '2026-01-01T00:00:00Z'}}],
    'messageHistory': [],
}


class FakeClaude:
    def __init__(self, *texts, stop_reason='end_turn'):
        self.texts, self.stop_reason, self.requests = list(texts), stop_reason, []
        self.beta = SimpleNamespace(messages=self)

    def create(self, **request):
        self.requests.append(request)
        block = SimpleNamespace(type='text', text=self.texts.pop(0))
        return SimpleNamespace(stop_reason=self.stop_reason, content=[block])


class FakeOmi:
    def __init__(self, *statuses):
        self.statuses, self.sent = list(statuses), []

    def post_message(self, text):
        self.sent.append(text)
        return self.statuses.pop(0) if self.statuses else 200

    def pending_prompts(self):
        return []


@pytest.fixture
def store(tmp_path):
    store = Store(str(tmp_path / 'friend.db'))
    store.import_state(STATE)
    return store


def test_import_then_export_keeps_everything(store):
    exported = store.export_state()
    assert exported == STATE


def test_export_keeps_history_and_active_events_apart(tmp_path):
    events = [{'index': str(i), 'chatEvent': {'textData': str(i)}} for i in range(1050)]
    state = {**STATE, 'messageHistory': events[:1000], 'activeChatEvents': events[1000:]}
    store = Store(str(tmp_path / 'long.db'))
    store.import_state(state)
    exported = store.export_state()
    assert exported['messageHistory'] == events[:1000] and exported['activeChatEvents'] == events[1000:]


def test_import_refuses_to_overwrite_or_load_junk(store):
    with pytest.raises(ValueError, match='already loaded'):
        store.import_state(STATE)
    with pytest.raises(ValueError, match='friendName'):
        store.import_state({}, replace=True)
    assert store.name == 'Pip'


def test_recall_finds_matches_and_linked_memories(store):
    found = recall('how is Miso the cat', store.memories(), store.connections())
    assert {m['id'] for m in found['memories']} == {'a', 'b'}
    assert found['links'] == [('a', 'CONNECTION_TYPE_SAME_TOPIC', 'b')]


def test_reply_uses_memory_and_records_the_exchange(store):
    claude = FakeClaude('Miso is great.')
    assert Brain(store, 'm', claude).reply('tell me about Miso') == 'Miso is great.'
    assert 'adopted a cat' in claude.requests[0]['messages'][0]['content']
    assert [e['textData'] for _, e in store.events(2)] == ['tell me about Miso', 'Miso is great.']
    assert store.get('totalChatEventCount') == '10'


def test_reflection_adds_memory_link_and_mood(store):
    answer = {
        'summary': 'They fed the cat.',
        'memories': [
            {
                'description': 'I heard Miso being fed',
                'links': [
                    {'from_id': 'a', 'type': 'CONNECTION_TYPE_SAME_TOPIC'},
                    {'from_id': 'nope', 'type': 'CONNECTION_TYPE_CAUSE'},
                ],
            }
        ],
        'interiority': 'Content.',
        'say': '',
    }
    assert Brain(store, 'm', FakeClaude(json.dumps(answer))).reflect(['User: here Miso']) == ''
    assert len(store.memories()) == 3 and len(store.connections()) == 2
    assert store.get('interiority') == 'Content.'


def test_a_refusal_is_not_saved_as_a_reply(store):
    with pytest.raises(BrainError):
        Brain(store, 'm', FakeClaude('partial', stop_reason='refusal')).reply('hi')
    assert len(store.events(10)) == 1


def _signed(secret, body):
    stamp = int(time.time())
    digest = hmac.new(secret.encode(), f'{stamp}.'.encode() + body, hashlib.sha256).hexdigest()
    return {'X-Omi-Signature': f't={stamp},v1={digest}'}


def _app(store, claude, omi):
    worker = Worker(store, Brain(store, 'm', claude), omi)
    return worker, TestClient(create_app(store, worker, uid='u', token='tok', start_worker=False))


def test_replies_go_to_the_chat_that_holds_button_presses(store):
    _, client = _app(store, FakeClaude(), FakeOmi())
    assert client.get('/.well-known/omi-tools.json').json()['chat_messages']['target'] == 'main'


def test_button_press_is_answered_once_in_omi(store):
    store.set('webhook_secret', 'whsec_x')
    omi = FakeOmi()
    worker, client = _app(store, FakeClaude('Hi there.'), omi)
    body = json.dumps({'id': 'p1', 'text': 'hello', 'is_test': False}).encode()
    for _ in range(2):
        assert client.post('/webhook/voice', content=body, headers=_signed('whsec_x', body)).status_code == 200
    worker.tick()
    worker.tick()
    assert omi.sent == ['Hi there.']


def test_unsigned_press_is_refused(store):
    store.set('webhook_secret', 'whsec_x')
    _, client = _app(store, FakeClaude(), FakeOmi())
    body = b'{"id": "p1", "text": "hello"}'
    assert client.post('/webhook/voice', content=body, headers=_signed('whsec_wrong', body)).status_code == 401
    assert store.next_prompt() is None


def test_rate_limited_reply_is_kept_for_later(store):
    store.queue_message('first')
    omi = FakeOmi(429)
    worker, _ = _app(store, FakeClaude(), omi)
    worker.tick()
    worker.tick()
    assert omi.sent == ['first']
    assert store._rows('SELECT text FROM outbox') == [('first',)]


def test_transcript_needs_token_and_owner_and_drops_repeats(store):
    _, client = _app(store, FakeClaude(), FakeOmi())
    payload = {'session_id': 'u', 'segments': [{'id': 's1', 'text': 'feed the cat', 'is_user': True}]}
    assert client.post('/webhook/transcript?token=no&uid=u', json=payload).status_code == 401
    assert client.post('/webhook/transcript?token=tok&uid=other', json=payload).status_code == 403
    for _ in range(2):
        assert client.post('/webhook/transcript?token=tok&uid=u', json=payload).json() == {}
    assert [line for _, line in store.heard_batch(4000, 0, force=True)] == ['User: feed the cat']


def _page(store, claude=None, omi=None):
    worker = Worker(store, Brain(store, 'm', claude or FakeClaude()), omi or FakeOmi())
    app = create_app(store, worker, uid='u', token='tok', view_token='v' * 20, start_worker=False)
    return worker, TestClient(app)


AUTH = {'Authorization': 'Bearer ' + 'v' * 20}


def test_private_page_needs_the_view_token(store):
    _, client = _page(store)
    assert client.get('/').status_code == 200 and 'adopted a cat' not in client.get('/').text
    for path in ('/api/graph', '/api/chat'):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={'Authorization': 'Bearer wrong'}).status_code == 401
    assert client.post('/api/chat', json={'text': 'hi'}).status_code == 401
    _, off = _app(store, FakeClaude(), FakeOmi())  # No view token set.
    assert off.get('/api/graph', headers={'Authorization': 'Bearer '}).status_code == 401


def test_map_has_bubbles_links_and_no_embeddings(store):
    data = _page(store)[1].get('/api/graph', headers=AUTH).json()
    assert [n['id'] for n in data['nodes']] == ['a', 'b']
    assert data['edges'] == [['a', 'b', 'CONNECTION_TYPE_SAME_TOPIC']]
    assert 'AAAA' not in json.dumps(data)


def test_typed_message_is_answered_on_the_page_only(store):
    omi = FakeOmi()
    worker, client = _page(store, FakeClaude('Typed reply.'), omi)
    assert client.post('/api/chat', json={'text': 'hi'}, headers=AUTH).status_code == 200
    assert client.get('/api/chat', headers=AUTH).json()['waiting'] == ['hi']
    worker.tick()
    chat = client.get('/api/chat', headers=AUTH).json()
    assert chat['waiting'] == [] and chat['messages'][-1]['text'] == 'Typed reply.'
    assert omi.sent == []


def test_check_in_texts_the_phone_once_after_silence(store):
    omi = FakeOmi()
    claude = FakeClaude(json.dumps({'say': 'How is Miso?'}))
    worker = Worker(store, Brain(store, 'm', claude), omi, proactive=True, gap_seconds=0, check_in_hours=2)
    store.set('last_activity', time.time() - 3 * 3600)
    worker.tick()
    worker.tick()
    assert omi.sent == ['How is Miso?'] and len(claude.requests) == 1


def test_no_unprompted_message_when_off_or_in_quiet_hours(store):
    store.set('last_activity', 0)
    for options in ({'proactive': False}, {'proactive': True, 'quiet_hours': (0, 24)}):
        claude = FakeClaude()
        Worker(store, Brain(store, 'm', claude), FakeOmi(), check_in_hours=1, **options).tick()
        assert claude.requests == []
    assert in_quiet_hours((22, 8), 23) and in_quiet_hours((22, 8), 3) and not in_quiet_hours((22, 8), 12)
