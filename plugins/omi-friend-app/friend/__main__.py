"""``python -m friend <import|export|chat|connect|serve>``"""

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Optional, Tuple

import anthropic

from friend.brain import Brain, BrainError
from friend.omi import Omi
from friend.store import Store


def _env(name: str) -> str:
    value = os.environ.get(name, '').strip()
    if not value:
        sys.exit(f'Set {name} first (see .env.example)')
    return value


def _number(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, '').strip() or default)
    except ValueError:
        sys.exit(f'{name} must be a number')


def _quiet_hours(value: str) -> Optional[Tuple[int, int]]:
    """``22-8`` means no unprompted messages from 22:00 to 08:00, server local time (set TZ)."""
    if not value.strip():
        return None
    try:
        start, end = (int(part) for part in value.split('-'))
        if not (0 <= start < 24 and 0 <= end < 24):
            raise ValueError
    except ValueError:
        sys.exit('FRIEND_QUIET_HOURS looks like 22-8')
    return start, end


def _omi() -> Omi:
    return Omi(
        uid=_env('OMI_UID'),
        app_id=_env('OMI_APP_ID'),
        app_key=_env('OMI_APP_API_KEY'),
        agent_key=_env('OMI_AGENT_API_KEY'),
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog='python -m friend')
    commands = parser.add_subparsers(dest='command', required=True)
    load = commands.add_parser('import', help='load a friend state file')
    load.add_argument('file')
    load.add_argument('--replace', action='store_true', help='overwrite the friend already loaded')
    save = commands.add_parser('export', help='write the friend back to a state file')
    save.add_argument('file')
    commands.add_parser('chat', help='talk in the terminal, without Omi')
    commands.add_parser('connect', help='point Omi button presses at this service')
    ping = commands.add_parser('ping', help='send one test message to your phone through Omi')
    ping.add_argument('text', nargs='?', default='Testing: can you see this?')
    serve = commands.add_parser('serve', help='run the web service')
    serve.add_argument('--port', type=int, default=8000)
    args = parser.parse_args()

    store = Store(os.environ.get('FRIEND_DB', 'data/friend.db'))
    if args.command == 'import':
        try:
            store.import_state(json.loads(Path(args.file).read_text(encoding='utf-8')), replace=args.replace)
        except (ValueError, KeyError) as error:
            sys.exit(f'Could not import: {error}')
        print(f'Loaded {store.name}: {len(store.memories())} memories, {len(store.connections())} links')
        return
    if not store.is_loaded:
        sys.exit('No friend loaded yet. Run: python -m friend import <file>')

    if args.command == 'export':
        target = Path(args.file)
        target.touch(mode=0o600)
        target.write_text(json.dumps(store.export_state(), ensure_ascii=False), encoding='utf-8')
        print(f'Wrote {target}')
        return

    if args.command == 'ping':
        status = _omi().post_message(args.text)
        meaning = {200: 'Sent. Check your phone.', 429: 'Omi limit reached (10 an hour). Try later.'}
        print(
            meaning.get(
                status, f'Omi refused it (HTTP {status}). Check OMI_APP_ID, its key, and that the app is installed.'
            )
        )
        return

    brain = Brain(store, os.environ.get('FRIEND_MODEL') or 'claude-opus-5-6')
    if args.command == 'chat':
        print(f'Talking with {store.name}. Ctrl-D to stop. What you say here is remembered.')
        lines = []
        while True:
            try:
                said = input('you> ').strip()
            except (EOFError, KeyboardInterrupt):
                break
            if said:
                try:
                    reply = brain.reply(said)
                except (BrainError, anthropic.AnthropicError, TypeError) as error:
                    print(f'No reply ({type(error).__name__}). Check your Claude sign-in.')
                    continue
                lines.append(f'User said to you: {said}\nYou answered: {reply}')
                print(f'{store.name}> {reply}')
        if lines:
            brain.reflect(lines)
    elif args.command == 'connect':
        omi = _omi()
        result = omi.use_webhook(_env('PUBLIC_URL').rstrip('/') + '/webhook/voice')
        store.set('webhook_secret', result['webhook_secret'])
        if result.get('is_lead_agent'):
            print(f'Button presses now go to {store.name}.')
        else:
            print('Saved, but another agent holds the button. Switch it in the Omi app: Settings > Integrations.')
        url = _env('PUBLIC_URL').rstrip('/')
        print(f'Live transcript webhook: {url}/webhook/transcript?token=<FRIEND_WEBHOOK_TOKEN>')
        print(f'Chat tools manifest:     {url}/.well-known/omi-tools.json')
    else:
        import uvicorn

        from friend.server import create_app
        from friend.worker import Worker

        omi = _omi()
        proactive = os.environ.get('FRIEND_PROACTIVE', '').lower() == 'true'
        worker = Worker(
            store,
            brain,
            omi,
            proactive=proactive,
            gap_seconds=_number('FRIEND_PROACTIVE_MINUTES', 30) * 60,
            quiet_hours=_quiet_hours(os.environ.get('FRIEND_QUIET_HOURS', '')),
            check_in_hours=_number('FRIEND_CHECKIN_HOURS', 0),
        )
        view_token = os.environ.get('FRIEND_VIEW_TOKEN', '').strip()
        if view_token and len(view_token) < 16:
            sys.exit('FRIEND_VIEW_TOKEN must be at least 16 characters: it guards all your memories')
        app = create_app(store, worker, uid=omi.uid, token=_env('FRIEND_WEBHOOK_TOKEN'), view_token=view_token)
        # No access log: the transcript URL carries the token.
        uvicorn.run(app, host='0.0.0.0', port=args.port, access_log=False)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    main()
