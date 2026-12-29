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
    def test_log_rotation_keeps_one_backup(self):
        import logging
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'booker.log'
            s.configure_logging(path)
            handler = s.logger.handlers[0]
            try:
                self.assertIsInstance(handler, logging.handlers.RotatingFileHandler)
                self.assertEqual(handler.backupCount, 1)
                self.assertEqual(handler.maxBytes, 5 * 1024 * 1024 // 2)
                handler.maxBytes = 150
                for number in range(20):
                    s.logger.info('entry %02d', number)
                backup = Path(str(path) + '.1')
                self.assertTrue(backup.exists())
                self.assertFalse(Path(str(path) + '.2').exists())
                self.assertIn('entry 19', path.read_text())
                self.assertNotIn('entry 00', path.read_text() + backup.read_text())
                for file in (path, backup):
                    self.assertLessEqual(file.stat().st_size, 150)
            finally:
                s.logger.removeHandler(handler)
                handler.close()

    def test_booking_logs_attempt_result_and_submission_without_secrets(self):
        from unittest.mock import Mock
        client = Mock()
        client.authenticated.side_effect = [
            page(''),
            page('<a href="/shift-entries?action=create&amp;shift_id=4711&amp;angeltype_id=7">Signup</a>'),
            page('<form method="post"><input name="_token" value="secret-token">'
                 '<textarea name="comment"></textarea><button name="submit">Save</button></form>'),
            page('<a href="/shifts/4711">Own</a>'),
        ]
        client.page.return_value = page('private response body')
        args = argparse.Namespace(api_key=None, timezone='Europe/Berlin')
        with self.assertLogs(s.logger, level='INFO') as logs:
            job = s.ShiftJob(4711)
            s.log_added(job)
            s.attempt(client, args, job)
        content = '\n'.join(logs.output)
        for expected in ('Shift added', 'Booking attempt started', 'Submitting signup form',
                         'Booking verified', 'Booking attempt result', 'booked=True', 'shift=4711'):
            self.assertIn(expected, content)
        self.assertNotIn('secret-token', content)
        self.assertNotIn('private response body', content)

    def test_booking_logs_retry_and_terminal_failure(self):
        from unittest.mock import Mock
        args = argparse.Namespace(api_key=None, timezone='Europe/Berlin')
        client = Mock()
        client.authenticated.return_value = page('Occupied')
        with self.assertLogs(s.logger, level='INFO') as logs:
            s.attempt(client, args, s.ShiftJob(4711))
        self.assertIn('no matching signup link', '\n'.join(logs.output))
        self.assertIn('next_at=', '\n'.join(logs.output))
        client.authenticated.side_effect = s.AuthenticationError('Session expired')
        with self.assertLogs(s.logger, level='INFO') as logs, self.assertRaises(s.AuthenticationError):
            s.attempt(client, args, s.ShiftJob(4711))
        self.assertIn('Booking attempt failed shift=4711 error=Session expired', '\n'.join(logs.output))

    def test_interrupted_login_prompts_again_despite_saved_cookies(self):
        from unittest.mock import Mock
        client = s.Client.__new__(s.Client)
        client.base = BASE
        client.has_cookies = True  # Anonymous cookies survived the first login page.
        form = page('<form action="/login" method="post"><input name="login">'
                    '<input name="password"><input name="_token" value="csrf"></form>', 'login')
        client.page = Mock(side_effect=[form, form, form, form,
                                        page('Welcome', 'news'), page('My shifts', 'users?action=view')])
        args = argparse.Namespace(url=BASE, cookies='cookies', user=None)
        with patch.object(s, 'Client', return_value=client), \
                patch.dict(s.os.environ, {}, clear=True), \
                patch('builtins.input', side_effect=[KeyboardInterrupt(), 'angel']) as prompt, \
                patch.object(s.getpass, 'getpass', return_value='password'):
            with self.assertRaises(KeyboardInterrupt):
                s.login(args)
            self.assertIs(s.login(args), client)
        self.assertEqual(prompt.call_count, 2)
        self.assertEqual(client.page.call_args_list[-1].args, ('users?action=view',))
        fields = client.page.call_args_list[-2].args[1]
        self.assertEqual(fields['_token'], 'csrf')
        self.assertEqual(fields['login'], 'angel')

    def test_valid_session_skips_credentials(self):
        from unittest.mock import Mock
        client = s.Client.__new__(s.Client)
        client.base = BASE
        client.page = Mock(return_value=page('My shifts', 'users?action=view'))
        args = argparse.Namespace(url=BASE, cookies='cookies')
        with patch.object(s, 'Client', return_value=client), \
                patch('builtins.input') as prompt, patch.object(s.getpass, 'getpass') as password:
            self.assertIs(s.login(args), client)
        prompt.assert_not_called()
        password.assert_not_called()
        client.page.assert_called_once_with('users?action=view')

    def test_login_post_requires_authenticated_followup(self):
        from unittest.mock import Mock
        client = s.Client.__new__(s.Client)
        client.base = BASE
        form = page('<form method="post"><input name="login"><input name="password"></form>', 'login')
        client.page = Mock(side_effect=[form, form, page('Redirected', 'news'), form])
        args = argparse.Namespace(url=BASE, cookies='cookies', user='angel')
        with patch.object(s, 'Client', return_value=client), \
                patch.dict(s.os.environ, {'ANGEL_PASSWORD': 'password'}), \
                self.assertRaises(s.AuthenticationError):
            s.login(args)
        self.assertEqual(client.page.call_args_list[-1].args, ('users?action=view',))

    def test_auth_failure_distinguished_from_network_errors(self):
        from unittest.mock import Mock
        from urllib.error import HTTPError, URLError
        client = s.Client.__new__(s.Client)
        client.base = BASE
        for response in (page('Please log in', 'login'),
                         HTTPError(BASE, 401, 'Unauthorized', {}, None)):
            client.page = Mock(side_effect=response) if isinstance(response, Exception) else Mock(return_value=response)
            with self.assertRaises(s.AuthenticationError):
                client.authenticated('users?action=view')
        args = argparse.Namespace(url=BASE, cookies='cookies')
        client.page = Mock(side_effect=URLError('offline'))
        with patch.object(s, 'Client', return_value=client), patch('builtins.input') as prompt:
            with self.assertRaises(URLError):
                s.login(args)
        prompt.assert_not_called()

    def test_guest_home_redirect_is_not_successful_authentication(self):
        from unittest.mock import Mock
        client = s.Client.__new__(s.Client)
        client.base = BASE
        client.page = Mock(return_value=page('Public home, no password form', ''))
        with self.assertRaises(s.AuthenticationError):
            client.authenticated('users?action=view')

    def test_startup_avoids_guest_404_route(self):
        from unittest.mock import Mock
        client = s.Client.__new__(s.Client)
        client.base = BASE
        form = page('<form action="/login" method="post"><input name="login">'
                    '<input name="password"></form>', 'login')
        def response(path, fields=None):
            if path == 'user-myshifts':
                raise s.HTTPError(BASE + path, 404, 'Not Found', {}, None)
            if path == 'users?action=view':
                return (page('My shifts', path) if client.logged_in
                        else page('Public home', ''))
            if path == 'login':
                return form
            if path == BASE + 'login' and fields is not None:
                client.logged_in = True
                return page('Welcome', 'news')
            self.fail(f'Unexpected path: {path}')
        client.logged_in = False
        client.page = Mock(side_effect=response)
        args = argparse.Namespace(url=BASE, cookies='cookies', user='angel')
        with patch.object(s, 'Client', return_value=client), \
                patch.dict(s.os.environ, {'ANGEL_PASSWORD': 'password'}):
            self.assertIs(s.login(args), client)
        self.assertTrue(client.logged_in)
        self.assertEqual(client.page.call_args_list[-1].args, ('users?action=view',))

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
                if path == 'users?action=view':
                    return page('<a href="/shifts?action=view&amp;shift_id=4711">Own</a>' if self.registered else '', path)
                if path == 'shifts?action=view&shift_id=4711':
                    self.reads += 1
                    if self.reads == 1:
                        return page('It becomes available for signup at 2026-12-28 10:30.')
                    if self.reads in (2, 3):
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
        self.assertEqual(events[1], 105)
        self.assertEqual(events[2], 400)
        self.assertEqual(events[3]['_token'], 'secret')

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

    def test_state_round_trip_and_instance_guard(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'shifts.json')
            self.assertEqual(s.load_jobs(path, BASE), [])
            jobs = [s.ShiftJob(1, status='Waiting', next_at=1234,
                               release_retry_pending=True),
                    s.ShiftJob(2, status='Booked', booked=True)]
            s.save_jobs(path, BASE, jobs)
            self.assertEqual(s.load_jobs(path, BASE), jobs)
            with self.assertRaises(s.Error):
                s.load_jobs(path, 'https://other.example/')
            s.save_jobs(path, BASE, jobs[1:])
            self.assertEqual([j.shift for j in s.load_jobs(path, BASE)], [2])
            self.assertEqual(Path(path).stat().st_mode & 0o777, 0o600)

    def test_waiting_job_does_not_block_another_shift(self):
        class Fake:
            def authenticated(self, path):
                if path == 'users?action=view':
                    return page('<a href="/shifts/2">Booked</a>', path)
                return page('It becomes available for signup at 2026-12-28 10:30.', path)
        args = argparse.Namespace(api_key=None, timezone='Europe/Berlin')
        waiting, booked = s.ShiftJob(4711), s.ShiftJob(2)
        with patch.object(s.time, 'time', return_value=100), patch.object(s.time, 'sleep') as sleep:
            s.attempt(Fake(), args, waiting)
            s.attempt(Fake(), args, booked)
        self.assertEqual(waiting.status, 'Waiting')
        self.assertTrue(booked.booked)
        sleep.assert_not_called()

    def test_added_shift_validation(self):
        self.assertEqual(s.parse_added_shift('42', BASE), 42)
        self.assertEqual(s.parse_added_shift(BASE + 'shifts?action=view&shift_id=42', BASE), 42)
        for value in ('0', '-1', 'https://other.example/shifts?action=view&shift_id=42',
                      BASE + 'shifts?action=delete&shift_id=42'):
            with self.assertRaises(s.Error):
                s.parse_added_shift(value, BASE)

    def test_removal_stops_further_requests(self):
        import threading
        from unittest.mock import Mock
        client = Mock()
        removed = threading.Event()
        active = s.ActiveClient(client, removed)
        active.authenticated('users?action=view')
        removed.set()
        with self.assertRaises(s.Removed):
            active.page('signup', {'submit': '1'})
        client.page.assert_not_called()

    def test_sort_jobs_by_each_column_with_missing_values_last(self):
        jobs = [s.ShiftJob(3, name='alpha', starts_at=200, status='Waiting', next_at=300),
                s.ShiftJob(1, name='Beta', starts_at=100, status='Booked', booked=True),
                s.ShiftJob(2, status='Error', failed=True, next_at=100)]
        for column, expected in enumerate(([1, 2, 3], [3, 1, 2], [1, 3, 2],
                                           [1, 2, 3], [3, 1, 2])):
            with self.subTest(column=column):
                self.assertEqual([job.shift for job in s.sort_jobs(jobs, column)], expected)
        self.assertEqual([job.shift for job in jobs], [3, 1, 2])

    def test_tui_add_remove_and_restore_without_cancelling_bookings(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        class Window:
            def __init__(self, keys):
                self.keys = iter(keys)
                self.lines = []
            def timeout(self, value): pass
            def getmaxyx(self): return 24, 160
            def erase(self): pass
            def refresh(self): pass
            def addnstr(self, y, x, text, count): self.lines.append(text)
            def get_wch(self): return next(self.keys)
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'shifts.json')
            jobs = [s.ShiftJob(1, status='Booked', booked=True, details_loaded=True,
                               name='Welcome desk', starts_at=1798448400, ends_at=1798455600),
                    s.ShiftJob(2, status='Waiting', next_at=2_000_000_000, details_loaded=True)]
            s.save_jobs(path, BASE, jobs)
            args = argparse.Namespace(shift=None, angel_type=None, state_file=path, url=BASE, timezone='Europe/Berlin')
            window = Window(['>', '>', '>', '>', '>', '<', '>',
                             'd', 'd', 'a', '4', '2', ' ', '7', '\n', 'q'])
            # Keep newly added work queued, so removal itself must issue no requests.
            with patch.object(s.sys.stdin, 'isatty', return_value=True), \
                    patch.object(s.sys.stdout, 'isatty', return_value=True), \
                    patch.object(s.curses, 'wrapper', side_effect=lambda fn: fn(window)), \
                    patch.object(s.threading.Thread, 'start'):
                client = Mock()
                self.assertEqual(s.run_tui(client, args), 0)
            client.assert_not_called()
            self.assertEqual(client.mock_calls, [])
            restored = s.load_jobs(path, BASE)
            self.assertEqual([(j.shift, j.angel_type) for j in restored], [(42, 7)])
            self.assertTrue(any('Booked' in line for line in window.lines))
            self.assertTrue(any('Welcome desk' in line and '12-28 10:00 - 12:00' in line
                                for line in window.lines))
            self.assertTrue(any('Name' in line and 'Shift time' in line for line in window.lines))
            self.assertTrue(any('Waiting' in line for line in window.lines))
            for label in s.SORT_COLUMNS:
                self.assertTrue(any(label + ' ↑' in line for line in window.lines))

    def test_shift_name_and_times_from_web_header(self):
        args = argparse.Namespace(timezone='Europe/Berlin')
        for start_label, end_label, date in (('Start', 'End', '2026-12-28'),
                                             ('Start', 'Ende', '28.12.2026')):
            detail = page('<h1><a href="/user-shifts">Back</a> Welcome &amp; Help '
                          '<small data-countdown-ts="1798448400">in 2 days</small></h1>'
                          '<h4>Title</h4><p class="lead">Morning desk</p>'
                          f'<h4>{start_label}</h4><p class="lead">{date} (Monday)<br>10:00</p>'
                          f'<h4>{end_label}</h4><p class="lead">{date} (Monday)<br>12:00</p>')
            job = s.ShiftJob(4711)
            s.update_shift_details(detail, args, job)
            self.assertEqual(job.name, 'Welcome & Help — Morning desk')
            self.assertEqual(job.starts_at, 1798448400)
            self.assertEqual(job.ends_at, datetime(2026, 12, 28, 12, tzinfo=ZoneInfo(args.timezone)).timestamp())
            self.assertTrue(job.details_loaded)

    def test_shift_details_fallback_without_countdown(self):
        job = s.ShiftJob(4711)
        args = argparse.Namespace(timezone='Europe/Berlin')
        s.update_shift_details(page('<h1>Night desk</h1><h4>Start</h4><p>2026-12-28<br>23:00</p>'
                                    '<h4>End</h4><p>2026-12-29<br>01:00</p>'), args, job)
        self.assertEqual(job.name, 'Night desk')
        self.assertEqual(job.ends_at - job.starts_at, 7200)
        # A page without metadata must not erase already known information.
        s.update_shift_details(page('Unavailable'), args, job)
        self.assertEqual(job.name, 'Night desk')
        self.assertEqual(job.ends_at - job.starts_at, 7200)

    def test_cross_origin_redirect_rejected(self):
        from urllib.request import Request
        with self.assertRaises(s.Error):
            s.Redirects().redirect_request(Request(BASE), None, 302, '', {}, 'https://other.example/')


if __name__ == '__main__':
    unittest.main()
