"""One friend's state in SQLite, imported from and exported to the friend state JSON format.

Every record is kept as the JSON it arrived as, so fields this service does not use (embeddings,
use counts, images) survive an import and export unchanged.
"""

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

CONNECTION_TYPES = tuple(
    f'CONNECTION_TYPE_{name}' for name in ('CHANGED', 'SAME_TOPIC', 'CAUSE', 'REACT', 'REASON', 'HINDERED_BY', 'WANT')
)
WEB_PREFIX = 'web:'
ACTIVE_EVENTS = 50
HISTORY_EVENTS = 1000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS memories (id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS connections (seq INTEGER PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (idx INTEGER PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inbox (id TEXT PRIMARY KEY, text TEXT NOT NULL, status TEXT NOT NULL,
                                  attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS outbox (seq INTEGER PRIMARY KEY, text TEXT NOT NULL, next_at REAL NOT NULL DEFAULT 0,
                                   attempts INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS heard (key TEXT PRIMARY KEY, line TEXT NOT NULL, at REAL NOT NULL,
                                  done INTEGER NOT NULL DEFAULT 0);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


class Store:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.RLock()
        with self._lock, self._db:
            self._db.executescript(_SCHEMA)
        Path(path).chmod(0o600)

    def close(self) -> None:
        self._db.close()

    def _rows(self, sql: str, *args: Any) -> List[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _write(self, sql: str, *args: Any) -> int:
        with self._lock, self._db:
            return self._db.execute(sql, args).rowcount

    # --- settings -------------------------------------------------------------------------------

    def get(self, key: str, default: Any = None) -> Any:
        rows = self._rows('SELECT value FROM meta WHERE key = ?', key)
        return json.loads(rows[0][0]) if rows else default

    def set(self, key: str, value: Any) -> None:
        self._write('INSERT OR REPLACE INTO meta VALUES (?, ?)', key, json.dumps(value))

    @property
    def name(self) -> str:
        return self.get('friendName') or 'Friend'

    @property
    def is_loaded(self) -> bool:
        return self.get('friendName') is not None

    # --- import and export ----------------------------------------------------------------------

    def import_state(self, state: Dict[str, Any], *, replace: bool = False) -> None:
        if not isinstance(state, dict) or not isinstance(state.get('friendName'), str):
            raise ValueError('Not a friend state file: "friendName" is missing')
        memory = state.get('memoryState') or {}
        elements = memory.get('elements', [])
        if not all(isinstance(e, dict) and e.get('id') and isinstance(e.get('description'), str) for e in elements):
            raise ValueError('Every memory needs an "id" and a "description"')
        if self.is_loaded and not replace:
            raise ValueError(f'{self.name} is already loaded here. Use --replace to overwrite.')

        events = {}
        for item in [*state.get('messageHistory', []), *state.get('activeChatEvents', [])]:
            events[int(item['index'])] = item['chatEvent']

        secret = self.get('webhook_secret')  # Belongs to this install, not to the friend.
        with self._lock, self._db:
            for table in ('meta', 'memories', 'connections', 'events', 'inbox', 'outbox', 'heard'):
                self._db.execute(f'DELETE FROM {table}')
            self._db.executemany(
                'INSERT OR REPLACE INTO memories VALUES (?, ?)', [(e['id'], json.dumps(e)) for e in elements]
            )
            self._db.executemany(
                'INSERT INTO connections (data) VALUES (?)', [(json.dumps(c),) for c in memory.get('connections', [])]
            )
            self._db.executemany('INSERT INTO events VALUES (?, ?)', [(i, json.dumps(e)) for i, e in events.items()])
            for key, value in state.items():
                if key not in ('memoryState', 'messageHistory', 'activeChatEvents'):
                    self._db.execute('INSERT INTO meta VALUES (?, ?)', (key, json.dumps(value)))
            if secret:
                self.set('webhook_secret', secret)

    def export_state(self) -> Dict[str, Any]:
        own_keys = ('webhook_secret', 'last_proactive', 'last_checkin', 'last_activity')
        state = {k: json.loads(v) for k, v in self._rows('SELECT key, value FROM meta') if k not in own_keys}
        # As in the source format, the history holds what came before the active events.
        events = [{'index': str(i), 'chatEvent': e} for i, e in self.events(HISTORY_EVENTS + ACTIVE_EVENTS)]
        state['activeChatEvents'] = events[-ACTIVE_EVENTS:]
        state['messageHistory'] = events[:-ACTIVE_EVENTS]
        state['memoryState'] = {'elements': self.memories(), 'connections': self.connections()}
        return state

    # --- memory and history ---------------------------------------------------------------------

    def memories(self) -> List[Dict[str, Any]]:
        return [json.loads(row[0]) for row in self._rows('SELECT data FROM memories ORDER BY rowid')]

    def connections(self) -> List[Dict[str, Any]]:
        return [json.loads(row[0]) for row in self._rows('SELECT data FROM connections ORDER BY seq')]

    def add_memory(self, description: str, links: Iterable[Dict[str, str]] = (), source: str = '') -> str:
        """Add a memory and link earlier memories to it. Links to unknown ids or types are dropped."""
        memory_id = str(uuid.uuid4())
        related = [{'textData': source, 'dateOccured': now_iso()}] if source else []
        data = {
            'id': memory_id,
            'description': description,
            'relatedEvents': related,
            'dateCreated': now_iso(),
            'useCount': '0',
        }
        with self._lock, self._db:
            self._db.execute('INSERT INTO memories VALUES (?, ?)', (memory_id, json.dumps(data)))
            for link in links:
                known = self._db.execute('SELECT 1 FROM memories WHERE id = ?', (link['from_id'],)).fetchone()
                if known and link['type'] in CONNECTION_TYPES:
                    edge = {'fromId': link['from_id'], 'toId': memory_id, 'connectionType': link['type']}
                    self._db.execute('INSERT INTO connections (data) VALUES (?)', (json.dumps(edge),))
        return memory_id

    def mark_used(self, memory_ids: Iterable[str]) -> None:
        with self._lock, self._db:
            for memory_id in memory_ids:
                row = self._db.execute('SELECT data FROM memories WHERE id = ?', (memory_id,)).fetchone()
                if row:
                    data = json.loads(row[0])
                    data['useCount'] = str(int(data.get('useCount', 0)) + 1)
                    self._db.execute('UPDATE memories SET data = ? WHERE id = ?', (json.dumps(data), memory_id))

    def events(self, limit: int) -> List[tuple]:
        rows = self._rows('SELECT idx, data FROM events ORDER BY idx DESC LIMIT ?', limit)
        return [(idx, json.loads(data)) for idx, data in reversed(rows)]

    def add_event(self, **fields: Any) -> None:
        event = {'dateOccured': now_iso(), 'clientSideMessageUuid': str(uuid.uuid4()), **fields}
        with self._lock, self._db:
            top = self._db.execute('SELECT COALESCE(MAX(idx), -1) FROM events').fetchone()[0]
            idx = max(top + 1, int(self.get('totalChatEventCount', 0)))
            self._db.execute('INSERT INTO events VALUES (?, ?)', (idx, json.dumps(event)))
            self.set('totalChatEventCount', str(idx + 1))

    # --- queues ---------------------------------------------------------------------------------

    def queue_prompt(self, prompt_id: str, text: str) -> bool:
        """False when this prompt was already received."""
        return (
            self._write('INSERT OR IGNORE INTO inbox (id, text, status) VALUES (?, ?, ?)', prompt_id, text, 'new') > 0
        )

    def next_prompt(self) -> Optional[tuple]:
        rows = self._rows(
            "SELECT id, text, attempts FROM inbox WHERE status = 'new' AND next_at <= ? ORDER BY rowid LIMIT 1",
            time.time(),
        )
        return rows[0] if rows else None

    def finish_prompt(self, prompt_id: str, reply: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE inbox SET status = 'done' WHERE id = ?", (prompt_id,))
            if not prompt_id.startswith(WEB_PREFIX):  # The private page reads replies from the history.
                self._db.execute('INSERT INTO outbox (text) VALUES (?)', (reply,))

    def retry_prompt(self, prompt_id: str, delay: float, give_up: bool) -> None:
        self._write(
            'UPDATE inbox SET status = ?, attempts = attempts + 1, next_at = ? WHERE id = ?',
            'failed' if give_up else 'new',
            time.time() + delay,
            prompt_id,
        )

    def waiting(self) -> List[str]:
        """What was typed on the private page and has no reply yet."""
        sql = "SELECT text FROM inbox WHERE status = 'new' AND id LIKE ? ORDER BY rowid"
        return [row[0] for row in self._rows(sql, WEB_PREFIX + '%')]

    def queue_message(self, text: str) -> None:
        self._write('INSERT INTO outbox (text) VALUES (?)', text)

    def next_message(self) -> Optional[tuple]:
        """The oldest unsent message, once it is due. Later ones wait behind it to keep their order."""
        rows = self._rows('SELECT seq, text, attempts, next_at FROM outbox ORDER BY seq LIMIT 1')
        return rows[0][:3] if rows and rows[0][3] <= time.time() else None

    def message_sent(self, seq: int) -> None:
        self._write('DELETE FROM outbox WHERE seq = ?', seq)

    def delay_message(self, seq: int, delay: float) -> None:
        self._write('UPDATE outbox SET attempts = attempts + 1, next_at = ? WHERE seq = ?', time.time() + delay, seq)

    def hear(self, key: str, line: str) -> None:
        self._write('INSERT OR IGNORE INTO heard (key, line, at) VALUES (?, ?, ?)', key, line, time.time())

    def heard_batch(self, max_chars: int, idle_seconds: float, *, force: bool = False) -> List[tuple]:
        """Unprocessed lines, once the talk has paused or there is a full batch of it."""
        rows = self._rows('SELECT key, line, at FROM heard WHERE done = 0 ORDER BY rowid')
        if not rows:
            return []
        batch, size = [], 0
        for key, line, _ in rows:
            if batch and size + len(line) > max_chars:
                return batch
            batch.append((key, line))
            size += len(line)
        return batch if force or size >= max_chars or time.time() - rows[-1][2] >= idle_seconds else []

    def heard_done(self, keys: Iterable[str]) -> None:
        # Keys stay (with the text cleared) so that a repeated delivery is still recognised.
        with self._lock, self._db:
            self._db.executemany("UPDATE heard SET done = 1, line = '' WHERE key = ?", [(k,) for k in keys])
            self._db.execute('DELETE FROM heard WHERE done = 1 AND at < ?', (time.time() - 86400,))
