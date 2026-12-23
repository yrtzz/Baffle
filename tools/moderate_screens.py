"""Moderate screen submissions with the operator's Firebase CLI login."""
import argparse
import base64
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
from community import VALID_ID, decode_file
from custom_screens import circular_preview
from animation_link import encode_animation


def firebase(*arguments):
    executable = shutil.which('firebase')
    if not executable:
        raise SystemExit('Install Firebase CLI and sign in before moderating submissions.')
    project = json.loads((ROOT / '.firebaserc').read_text(encoding='utf-8'))['projects']['default']
    result = subprocess.run([executable, *arguments, '--project', project, '--json'],
                            cwd=ROOT, text=True, capture_output=True, encoding='utf-8')
    if result.returncode:
        raise SystemExit(result.stderr.strip() or result.stdout.strip() or 'Firebase request failed.')
    return result.stdout


def read_database(route, *options):
    with TemporaryDirectory() as directory:
        output = Path(directory) / 'result.json'
        firebase('database:get', route, '--output', str(output), *options)
        return json.loads(output.read_text(encoding='utf-8'))


def read_submission(uid):
    submission = read_database(f'/submissions/{uid}')
    if not isinstance(submission, dict):
        raise SystemExit('No pending submission for that account.')
    title = submission.get('title')
    if not isinstance(title, str) or not title.strip() or len(title) > 80:
        raise SystemExit('Invalid screen title.')
    return title, submission['format'], decode_file(submission.get('data'), submission['format'])


def update(values):
    with TemporaryDirectory() as path:
        changes = Path(path) / 'changes.json'
        changes.write_text(json.dumps(values), encoding='utf-8')
        firebase('database:update', '/', str(changes), '--force')


def publish(uid):
    title, fmt, data = read_submission(uid)
    with TemporaryDirectory() as directory:
        path = Path(directory) / f'screen.{fmt}'
        path.write_bytes(data)
        if fmt == 'gif':
            encode_animation(path, compact=True)
        preview = circular_preview(path).resize((96, 96), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        preview.save(buffer, format='PNG', optimize=True)
    screen_id = f'{time.time_ns() // 1_000_000}-{uuid4().hex[:10]}'
    encode = base64.b64encode
    update({
        f'catalog/{screen_id}': {'title': title, 'format': fmt, 'preview': encode(buffer.getvalue()).decode()},
        f'files/{screen_id}': encode(data).decode(),
        f'submissions/{uid}': None,
    })
    print(f'Published {screen_id}')
    return screen_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('pending', 'review', 'approve', 'reject'))
    parser.add_argument('uid', nargs='?')
    parser.add_argument('--output', type=Path, default=Path.cwd())
    args = parser.parse_args()
    if args.action == 'pending':
        pending = read_database('/submissions', '--shallow') or {}
        print('\n'.join(sorted(pending)) if pending else 'No pending submissions.')
        return
    if not args.uid or not VALID_ID.fullmatch(args.uid):
        parser.error('a valid account UID is required')
    if args.action == 'review':
        title, fmt, data = read_submission(args.uid)
        target = args.output / f'{args.uid}.{fmt}'
        with target.open('xb') as file:
            file.write(data)
        print(f'{title}: {target}')
    elif args.action == 'approve':
        publish(args.uid)
    else:
        update({f'submissions/{args.uid}': None})
        print('Submission rejected.')


if __name__ == '__main__':
    main()
