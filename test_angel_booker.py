import argparse
import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import angel_booker as s

BASE = 'https://engel.example/'


def page(html, path='shifts?action=view&shift_id=4711'):
    return s.Page(html, BASE + path)


class Tests(unittest.TestCase):
    def test_release_notice_only_and_timezone(self):
        de = page('<div>Diese Schicht liegt in der fernen Zukunft. Du kannst dich ab <b>28.12.2026 10:30</b> eintragen.</div>')
        expected = datetime(2026, 12, 28, 10, 30, tzinfo=ZoneInfo('Europe/Berlin')).timestamp()
        self.assertEqual(s.web_release(de, 'Europe/Berlin'), expected)
        en = page('It becomes available for signup at 2026-12-28 10:30.')
        self.assertEqual(s.web_release(en, 'Europe/Berlin'), expected)
        self.assertIsNone(s.web_release(page('Shift starts at 2026-12-28 10:30'), 'Europe/Berlin'))

    def test_api_effective_window_and_older_version(self):
        class API:
            def json(self, path, key):
                return ([{'id': 7, 'shift': {'signup_advance': 3600}}] if path == 'shifttypes'
                        else [{'id': 4711, 'starts_at': '2026-12-28T10:00:00Z'}])
        self.assertEqual(s.api_release(API(), 'key', 4711),
                         datetime.fromisoformat('2026-12-28T09:00:00+00:00').timestamp())

    def test_exact_shift_role_and_entity_decoding(self):
        p = page('<a href="/shift-entries?action=create&amp;shift_id=4711&amp;angeltype_id=7">Sign up</a>'
                 '<a href="/shift-entries?action=create&amp;shift_id=4712&amp;angeltype_id=8">Other</a>')
        self.assertEqual(len(s.signup_links(p, 4711, 7)), 1)
        self.assertEqual(s.signup_links(p, 4711, 8), [])
        self.assertFalse(s.is_own_shift(page('<a href="/shifts/47110">Other</a>'), 4711))

    def test_wait_release_then_full_then_signup_and_verify(self):
        events = []
        class Fake:
            def __init__(self, *a):
                self.has_cookies = True
                self.reads = 0
                self.registered = False
            def authenticated(self, path):
                if path == 'user-myshifts':
                    return page('<a href="/shifts?action=view&amp;shift_id=4711">Own</a>' if self.registered else '', path)
                if path == 'shifts?action=view&shift_id=4711':
                    self.reads += 1
                    if self.reads == 1:
                        return page('It becomes available for signup at 2026-12-28 10:30.')
                    if self.reads == 2:
                        return page('Occupied')
                    return page('<a href="/shift-entries?action=create&amp;shift_id=4711&amp;angeltype_id=7">Sign up</a>')
                return page('<form method="post"><input name="_token" value="secret"><textarea name="comment"></textarea><button name="submit">Save</button></form>', path)
            def page(self, url, fields):
                self.registered = True
                events.append(fields)
                return page('Not sufficient by itself')
        args = argparse.Namespace(url=BASE, cookies='cookies.txt', api_key=None, shift=4711,
                                  angel_type=None, timezone='Europe/Berlin')
        def wait(target):
            events.append(target)
        with patch.object(s, 'Client', Fake), patch.object(s.time, 'time', return_value=100), patch.object(s, 'wait_until', side_effect=wait):
            self.assertEqual(s.run(args), 0)
        self.assertEqual(events[0], datetime(2026, 12, 28, 10, 30, tzinfo=ZoneInfo('Europe/Berlin')).timestamp())
        self.assertEqual(events[1], 160)
        self.assertEqual(events[2]['_token'], 'secret')

    def test_shift_url_cli(self):
        import sys
        for url, base in [
            ('https://engel.events.ccc.de/shifts?action=view&shift_id=6443', 'https://engel.events.ccc.de/'),
            ('https://example.org/event/shifts?action=view&shift_id=6443', 'https://example.org/event/'),
        ]:
            with patch.object(sys, 'argv', ['angel-booker', '--shift-url', url]), patch.object(s, 'run', return_value=0) as run:
                self.assertEqual(s.main(), 0)
                self.assertEqual(run.call_args.args[0].shift, 6443)
                self.assertEqual(run.call_args.args[0].url, base)

    def test_shift_url_rejects_invalid_targets(self):
        import contextlib
        import io
        import sys
        for arguments in [
            ['--shift', '1', '--shift-url', BASE + 'shifts?action=view&shift_id=2'],
            ['--shift-url', BASE + 'shifts?action=view&shift_id=1&shift_id=2'],
            ['--shift-url', BASE + 'shifts?action=delete&shift_id=1'],
            ['--shift-url', BASE + 'shifts?action=view&shift_id=0'],
            ['--shift-url', 'http://example.org/shifts?action=view&shift_id=1'],
        ]:
            with patch.object(sys, 'argv', ['angel-booker'] + arguments), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                s.main()
            self.assertEqual(error.exception.code, 2)

    def test_actual_web_shift_routes(self):
        self.assertTrue(s.is_shift_url(BASE + 'shifts?action=view&shift_id=4711', 4711))
        self.assertFalse(s.is_shift_url(BASE + 'shifts?action=view&shift_id=47110', 4711))
        self.assertFalse(s.is_shift_url(BASE + 'shifts?action=next&shift_id=4711', 4711))
        self.assertTrue(s.is_own_shift(page('<a href="/shifts?action=view&amp;shift_id=4711">Own</a>'), 4711))

    def test_wait_does_not_make_requests(self):
        with patch.object(s.time, 'time', side_effect=[100, 130, 160]), patch.object(s.time, 'sleep') as sleep:
            s.wait_until(160)
        self.assertEqual([x.args[0] for x in sleep.call_args_list], [30, 30])

    def test_cross_origin_redirect_rejected(self):
        from urllib.request import Request
        with self.assertRaises(s.Error):
            s.Redirects().redirect_request(Request(BASE), None, 302, '', {}, 'https://other.example/')


if __name__ == '__main__':
    unittest.main()
