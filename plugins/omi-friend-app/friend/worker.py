"""One thread that does the slow work in order, so the webhooks can answer at once."""

import logging
import threading
import time
from datetime import datetime
from typing import Optional, Tuple

from friend.brain import Brain
from friend.omi import Omi
from friend.store import Store

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
BATCH_CHARS = 4000
IDLE_SECONDS = 120
RATE_LIMIT_WAIT = 600
PROACTIVE_GAP = 1800


def in_quiet_hours(quiet: Optional[Tuple[int, int]], hour: int) -> bool:
    if quiet is None:
        return False
    start, end = quiet
    return start <= hour < end if start <= end else hour >= start or hour < end


def _backoff(attempts: int) -> float:
    return min(30 * 2**attempts, 1800)


class Worker:
    def __init__(
        self,
        store: Store,
        brain: Brain,
        omi: Omi,
        *,
        proactive: bool = False,
        gap_seconds: float = PROACTIVE_GAP,
        quiet_hours: Optional[Tuple[int, int]] = None,
        check_in_hours: float = 0,
    ):
        self.store = store
        self.brain = brain
        self.omi = omi
        self.proactive = proactive
        self.gap_seconds = gap_seconds
        self.quiet_hours = quiet_hours
        self.check_in_hours = check_in_hours
        self.wake = threading.Event()
        self._stop = threading.Event()
        self._reflect_after = 0.0
        self._reflect_failures = 0
        self._thread = threading.Thread(target=self._run, name='friend-worker', daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.wake.set()
        self._thread.join(timeout=10)

    def _run(self) -> None:
        try:
            for prompt in self.omi.pending_prompts():  # Presses made while we were down.
                self.store.queue_prompt(prompt['id'], prompt['text'])
                self.omi.ack(prompt['id'])
        except Exception as error:
            logger.warning('could not fetch missed prompts: %s', type(error).__name__)
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as error:
                # Only the type: the message of an error can quote private speech.
                logger.error('worker error: %s', type(error).__name__)
            self.wake.wait(timeout=2)
            self.wake.clear()

    def tick(self) -> None:
        self._answer()
        self._reflect()
        self._check_in()
        self._send()

    def _answer(self) -> None:
        item = self.store.next_prompt()
        if item is None:
            return
        prompt_id, text, attempts = item
        try:
            reply = self.brain.reply(text)
        except Exception as error:
            give_up = attempts + 1 >= MAX_ATTEMPTS
            self.store.retry_prompt(prompt_id, _backoff(attempts), give_up)
            logger.warning('no reply yet (attempt %d): %s', attempts + 1, type(error).__name__)
            if give_up:
                self.store.queue_message('I heard you, but I could not answer that one. Try me again.')
            return
        self.store.finish_prompt(prompt_id, reply)
        self.store.set('last_activity', time.time())
        self.store.hear(f'chat:{prompt_id}', f'User said to you: {text}\nYou answered: {reply}')

    def _reflect(self) -> None:
        if time.time() < self._reflect_after:
            return
        batch = self.store.heard_batch(BATCH_CHARS, IDLE_SECONDS)
        if not batch:
            return
        try:
            say = self.brain.reflect([line for _, line in batch])
        except Exception as error:
            self._reflect_failures += 1
            self._reflect_after = time.time() + _backoff(self._reflect_failures)
            logger.warning('reflection failed: %s', type(error).__name__)
            if self._reflect_failures >= MAX_ATTEMPTS:  # Do not let one bad batch block all later ones.
                self.store.heard_done(key for key, _ in batch)
                self._reflect_failures = 0
            return
        self._reflect_failures = 0
        self.store.heard_done(key for key, _ in batch)
        self._speak_first(say)

    def _may_speak_first(self) -> bool:
        return (
            self.proactive
            and not in_quiet_hours(self.quiet_hours, datetime.now().hour)
            and time.time() - self.store.get('last_proactive', 0) >= self.gap_seconds
        )

    def _speak_first(self, say: str) -> None:
        if say and self._may_speak_first():
            self.store.set('last_proactive', time.time())
            self.store.add_event(textData=say)
            self.store.queue_message(say)

    def _check_in(self) -> None:
        """Reach out after a long quiet, at most once per quiet stretch of ``check_in_hours``."""
        if not self.check_in_hours or not self._may_speak_first():
            return
        now = time.time()
        last = self.store.get('last_activity')
        if last is None:
            self.store.set('last_activity', now)
            return
        wait = self.check_in_hours * 3600
        if now - last < wait or now - self.store.get('last_checkin', 0) < wait:
            return
        self.store.set('last_checkin', now)  # Before asking, so a failure does not repeat every tick.
        try:
            say = self.brain.check_in((now - last) / 3600)
        except Exception as error:
            logger.warning('check-in failed: %s', type(error).__name__)
            return
        self._speak_first(say)

    def _send(self) -> None:
        item = self.store.next_message()
        if item is None:
            return
        seq, text, attempts = item
        try:
            status = self.omi.post_message(text)
        except Exception as error:
            self.store.delay_message(seq, _backoff(attempts))
            logger.warning('could not reach Omi: %s', type(error).__name__)
            return
        if 200 <= status < 300:
            self.store.message_sent(seq)
        else:
            self.store.delay_message(seq, RATE_LIMIT_WAIT if status == 429 else _backoff(attempts))
            logger.warning('Omi did not take a message: HTTP %d', status)
