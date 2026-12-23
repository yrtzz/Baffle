import base64
import io
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import community
import custom_screens


def image_data(fmt='PNG'):
    stream = io.BytesIO()
    Image.new('RGB', (64, 64), 'blue').save(stream, format=fmt)
    return base64.b64encode(stream.getvalue()).decode()


class CommunityTests(unittest.TestCase):
    def test_guest_can_browse_and_import_without_a_token(self):
        client = community.CommunityClient()
        entry = {'title': 'Planet', 'format': 'png', 'preview': image_data()}
        with tempfile.TemporaryDirectory() as directory:
            with (patch.object(custom_screens, 'LIBRARY', Path(directory) / 'screens'),
                  patch.object(client, '_database', side_effect=[{'one': entry}, image_data()]) as database):
                screens = client.list_screens()
                result = client.download(screens[0])
                self.assertTrue(result.exists())
                self.assertEqual(screens[0].thumbnail().size, (64, 64))
                self.assertNotIn('token', database.call_args_list[0].kwargs)
                self.assertNotIn('token', database.call_args_list[1].kwargs)

    def test_submission_uses_account_ticket_and_preserves_pending_item(self):
        client = community.CommunityClient()
        session = community.Session('test-user', 'a@example.com', 'test-ticket', time.monotonic() + 60)
        with tempfile.TemporaryDirectory() as directory:
            picture = Path(directory) / 'screen.png'
            picture.write_bytes(base64.b64decode(image_data()))
            with patch.object(client, '_database', side_effect=[None, None, {'title': True}]) as database:
                client.submit(session, picture, 'Planet')
                publish = database.call_args_list[1]
                self.assertEqual(publish.args, ('submissions/test-user',))
                self.assertEqual(publish.kwargs['method'], 'PUT')
                self.assertEqual(publish.kwargs['token'], 'test-ticket')
                self.assertEqual(publish.kwargs['data']['title'], 'Planet')
                with self.assertRaisesRegex(community.CommunityError, 'waiting for review'):
                    client.submit(session, picture, 'Other')
                self.assertEqual(database.call_count, 3)

    def test_unverified_account_cannot_get_a_publish_session(self):
        client = community.CommunityClient()
        with patch.object(client, '_auth', side_effect=[
                {'idToken': 'test-ticket'}, {'users': [{'emailVerified': False}]}, None]) as auth:
            with self.assertRaisesRegex(community.CommunityError, 'verify your email'):
                client.sign_in('a@example.com', 'password')
            self.assertEqual(auth.call_args.args[0], 'sendOobCode')

    def test_download_rejects_mismatched_file_type(self):
        with self.assertRaises(community.CommunityError):
            community.decode_file(image_data('JPEG'), 'png')
