"""Engelsystem CLI using the regular, CSRF-protected signup flow."""
import argparse
import curses
import queue
import threading
import tempfile
from dataclasses import asdict, dataclass, replace
import getpass
import http.cookiejar
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import sys
import time
from datetime import datetime
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo


logger = logging.getLogger('angel_booker')
logger.addHandler(logging.NullHandler())
logger.propagate = False


def configure_logging(path):
    """Append timestamped logs without disturbing the curses display."""
    handler = RotatingFileHandler(
        path, maxBytes=5 * 1024 * 1024 // 2, backupCount=1, encoding='utf-8')
    handler.setFormatter(logging.Formatter(
        '%(asctime)s %(levelname)s %(message)s', datefmt='%Y-%m-%dT%H:%M:%S%z'))
    for old in logger.handlers[:]:
        logger.removeHandler(old)
        old.close()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def log_added(job):
    logger.info('Shift added shift=%s angel_type=%s', job.shift, job.angel_type)


def log_time(timestamp):
    return datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec='seconds') if timestamp else '-'


class Error(Exception):
    pass


class AuthenticationError(Error):
    pass


class Page(HTMLParser):
    def __init__(self, html, url):
        super().__init__(convert_charrefs=True)
        self.url, self.links, self.forms, self.text = url, [], [], []
        self.form = None
        self.heading = ''
        self.section = ''
        self.blocks = {}
        self.capture = None
        self.capture_text = []
        self.heading_skip = 0
        self.start_timestamp = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ('h1', 'h4', 'p'):
            self.capture = tag
            self.capture_text = []
        if self.capture == 'h1' and tag in ('a', 'small'):
            self.heading_skip += 1
        if tag == 'br' and self.capture:
            self.capture_text.append(' ')
        if self.capture == 'h1' and a.get('data-countdown-ts', '').isdigit():
            self.start_timestamp = float(a['data-countdown-ts'])
        if tag == 'a' and a.get('href'):
            self.links.append(urljoin(self.url, a['href']))
        if tag == 'form':
            self.form = {'url': urljoin(self.url, a.get('action') or self.url),
                         'method': a.get('method', 'get').lower(), 'fields': {}}
            self.forms.append(self.form)
        if self.form is not None and tag in ('input', 'textarea', 'button', 'select') and a.get('name'):
            if 'disabled' not in a and a.get('type') not in ('checkbox', 'radio'):
                self.form['fields'][a['name']] = a.get('value', '')

    def handle_endtag(self, tag):
        if self.capture == 'h1' and tag in ('a', 'small'):
            self.heading_skip = max(0, self.heading_skip - 1)
        if tag == self.capture:
            value = ' '.join(''.join(self.capture_text).split())
            if tag == 'h1':
                self.heading = value
            elif tag == 'h4':
                self.section = value.lower()
            elif tag == 'p' and self.section:
                self.blocks.setdefault(self.section, value)
                self.section = ''
            self.capture = None
        if tag == 'form':
            self.form = None

    def handle_data(self, data):
        self.text.append(data)
        if self.capture and not (self.capture == 'h1' and self.heading_skip):
            self.capture_text.append(data)

    @property
    def plain(self):
        return ' '.join(' '.join(self.text).split())

    @property
    def login(self):
        return any('password' in f['fields'] for f in self.forms)


def same_origin(a, b):
    return urlsplit(a)[:2] == urlsplit(b)[:2]


class Redirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not same_origin(req.full_url, newurl):
            raise Error('Weiterleitung auf andere Domain blockiert. Für SSO --cookies verwenden.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Client:
    def __init__(self, base, cookies='cookies'):
        self.base = base.rstrip('/') + '/'
        self.cookies = cookies or 'cookies'
        self.jar = http.cookiejar.MozillaCookieJar(self.cookies)
        if os.path.exists(self.cookies):
            self.jar.load(ignore_discard=True)
        self.has_cookies = any(True for _ in self.jar)
        self.opener = build_opener(HTTPCookieProcessor(self.jar), Redirects())

    def request(self, path, fields=None, api_key=None):
        url = urljoin(self.base, path)
        if not same_origin(self.base, url):
            raise Error('Formular verweist auf eine andere Domain.')
        headers = {'User-Agent': 'angel-booker/0.1', 'Accept-Language': 'en-US,en;q=0.9'}
        if api_key:
            headers['Authorization'] = 'Bearer ' + api_key
        data = urlencode(fields).encode() if fields is not None else None
        with self.opener.open(Request(url, data=data, headers=headers), timeout=30) as response:
            body = response.read().decode('utf-8')
            # Session cookies must survive process restarts; keep the file private.
            fd = os.open(self.cookies, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)
            os.chmod(self.cookies, 0o600)
            self.jar.save(ignore_discard=True)
            return body, response.url

    def page(self, path, fields=None):
        html, url = self.request(path, fields)
        return Page(html, url)

    def json(self, path, key):
        raw, _ = self.request('api/v0-beta/' + path, api_key=key)
        return json.loads(raw)['data']

    def authenticated(self, path):
        try:
            page = self.page(path)
        except HTTPError as exc:
            if exc.code == 401:
                exc.close()
                raise AuthenticationError('Sitzung abgelaufen. Bitte erneut anmelden bzw. Cookies erneuern.') from exc
            raise
        if page.login or urlsplit(page.url).path.rstrip('/').endswith('/login'):
            raise AuthenticationError('Sitzung abgelaufen. Bitte erneut anmelden bzw. Cookies erneuern.')
        # The public users controller sends guests to the home page, which may
        # contain no login form. Only the requested own-profile page proves access.
        if path == 'users?action=view':
            expected = urlsplit(urljoin(self.base, path))
            actual = urlsplit(page.url)
            query = parse_qs(actual.query)
            if (not same_origin(page.url, self.base)
                    or actual.path.rstrip('/') != expected.path.rstrip('/')
                    or query.get('action') != ['view'] or 'user_id' in query):
                raise AuthenticationError('Sitzung nicht angemeldet. Bitte erneut anmelden.')
        return page


def web_release(page, timezone):
    """Only parse dates attached to the actual release notice, never shift dates."""
    patterns = [
        (r'It becomes available for signup at\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2})', '%Y-%m-%d %H:%M'),
        (r'Du kannst dich ab\s+(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2})\s+eintragen', '%d.%m.%Y %H:%M'),
    ]
    for pattern, fmt in patterns:
        match = re.search(pattern, page.plain)
        if match:
            return datetime.strptime(match[1], fmt).replace(tzinfo=ZoneInfo(timezone)).timestamp()
    return None


def api_release(client, key, shift_id):
    types = client.json('shifttypes', key)
    for shift_type in types:
        shifts = client.json(f"shifttypes/{shift_type['id']}/shifts", key)
        for shift in shifts:
            if shift['id'] == shift_id:
                advance = shift_type.get('shift', {}).get('signup_advance')
                if advance is None:
                    return None  # Older API or no time restriction; web notice remains authoritative.
                return datetime.fromisoformat(shift['starts_at'].replace('Z', '+00:00')).timestamp() - advance
    return None


def signup_links(page, shift_id, angel_type):
    links = []
    for link in page.links:
        q = parse_qs(urlsplit(link).query)
        if (urlsplit(link).path.rstrip('/').endswith('/shift-entries')
                and q.get('action') == ['create'] and q.get('shift_id') == [str(shift_id)]
                and q.get('angeltype_id')
                and (angel_type is None or q['angeltype_id'] == [str(angel_type)])):
            links.append(link)
    return list(dict.fromkeys(links))


def is_shift_url(url, shift_id):
    parsed = urlsplit(url)
    query = parse_qs(parsed.query)
    return (parsed.path.rstrip('/').endswith(f'/shifts/{shift_id}')
            or (parsed.path.rstrip('/').endswith('/shifts')
                and query.get('action') == ['view']
                and query.get('shift_id') == [str(shift_id)]))


def is_own_shift(page, shift_id):
    return any(is_shift_url(link, shift_id) for link in page.links)


def wait_until(timestamp):
    print('Warte bis ' + datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec='seconds'), flush=True)
    while True:
        remaining = timestamp - time.time()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 30))


def login(args):
    client = Client(args.url, args.cookies)
    # Anonymous sessions also have cookies, e.g. after an interrupted login.
    try:
        client.authenticated('users?action=view')
    except AuthenticationError:
        pass
    else:
        return client
    page = client.page('login')
    forms = [f for f in page.forms if 'login' in f['fields'] and 'password' in f['fields']]
    if len(forms) != 1:
        raise Error('Kein eindeutiges Passwort-Login gefunden. Für SSO --cookies verwenden.')
    form = forms[0]
    fields = dict(form['fields'], login=args.user or input('Engelname: '),
                  password=os.environ.get('ANGEL_PASSWORD') or getpass.getpass('Passwort: '), submit='1')
    if form['method'] != 'post':
        raise Error('Login-Formular verwendet kein POST.')
    page = client.page(form['url'], fields)
    if page.login or urlsplit(page.url).path.rstrip('/').endswith('/login'):
        raise AuthenticationError('Login fehlgeschlagen.')
    # A redirect or a successful POST alone does not prove authentication.
    try:
        client.authenticated('users?action=view')
    except AuthenticationError as exc:
        raise AuthenticationError('Login fehlgeschlagen. Bitte erneut anmelden.') from exc
    return client


@dataclass
class ShiftJob:
    shift: int
    angel_type: object = None
    status: str = 'Queued'
    next_at: float = 0
    booked: bool = False
    failed: bool = False
    release: object = None
    initialized: bool = False
    release_retry_pending: bool = False
    name: str = ''
    starts_at: object = None
    ends_at: object = None
    details_loaded: bool = False


def update_shift_details(page, args, job):
    title = page.blocks.get('title') or page.blocks.get('titel')
    name = page.heading
    if title and title != name:
        name = f'{name} — {title}' if name else title
    if name:
        job.name = name
    def timestamp(labels):
        value = next((page.blocks[label] for label in labels if label in page.blocks), '')
        match = re.search(r'(\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4}).*?(\d{2}:\d{2})', value)
        if match:
            fmt = '%Y-%m-%d %H:%M' if '-' in match[1] else '%d.%m.%Y %H:%M'
            try:
                return datetime.strptime(f'{match[1]} {match[2]}', fmt).replace(tzinfo=ZoneInfo(args.timezone)).timestamp()
            except ValueError:
                pass
        return None
    job.starts_at = page.start_timestamp or timestamp(('start', 'beginn')) or job.starts_at
    job.ends_at = timestamp(('end', 'ende')) or job.ends_at
    job.details_loaded = True


def fetch_shift_details(client, args, job):
    page = client.authenticated('shifts?' + urlencode({'action': 'view', 'shift_id': job.shift}))
    if not is_shift_url(page.url, job.shift):
        raise Error('Schichtseite nicht gefunden oder kein Zugriff.')
    update_shift_details(page, args, job)
    return page


def attempt(client, args, job):
    logger.info('Booking attempt started shift=%s angel_type=%s', job.shift, job.angel_type)
    started = time.monotonic()
    try:
        _attempt(client, args, job)
    except Removed:
        logger.info('Booking attempt stopped shift=%s reason=removed', job.shift)
        raise
    except Exception as exc:
        # Never dump request objects, form fields, cookies or response bodies.
        detail = str(exc) if isinstance(exc, Error) else type(exc).__name__
        logger.error('Booking attempt failed shift=%s error=%s elapsed_seconds=%.3f',
                     job.shift, detail, time.monotonic() - started)
        raise
    else:
        logger.info('Booking attempt result shift=%s status=%s booked=%s next_at=%s elapsed_seconds=%.3f',
                    job.shift, job.status, job.booked, log_time(job.next_at) if not job.booked else '-',
                    time.monotonic() - started)


def _attempt(client, args, job):
    """Perform one attempt; waiting is handled by the scheduler."""
    delay = 5 if job.release_retry_pending else 300
    job.release_retry_pending = False
    try:
        if not job.initialized:
            job.initialized = True
            if args.api_key:
                try:
                    job.release = api_release(client, args.api_key, job.shift)
                except (HTTPError, URLError, ValueError, KeyError) as exc:
                    logger.info('API release lookup unavailable shift=%s error=%s; using web notice',
                                job.shift, type(exc).__name__)
                    pass  # The web notice remains authoritative.
        if is_own_shift(client.authenticated('users?action=view'), job.shift):
            logger.info('Booking verified in own shifts shift=%s', job.shift)
            job.status = 'Booked'
            job.booked = True
            return
        page = fetch_shift_details(client, args, job)
        web_time = web_release(page, args.timezone)
        target = web_time if web_time is not None else job.release
        job.release = None
        if target is not None and target > time.time():
            job.next_at = target
            job.status = 'Waiting'
            job.release_retry_pending = True
            return
        links = signup_links(page, job.shift, job.angel_type)
        if len(links) > 1:
            ids = [parse_qs(urlsplit(link).query)['angeltype_id'][0] for link in links]
            raise Error('Mehrere Engeltypen verfügbar: ' + ', '.join(ids) + '. Bitte --angel-type angeben.')
        logger.info('Signup options shift=%s matching_links=%s', job.shift, len(links))
        if links:
            role = parse_qs(urlsplit(links[0]).query)['angeltype_id'][0]
            logger.info('Opening signup confirmation shift=%s angel_type=%s', job.shift, role)
            confirmation = client.authenticated(links[0])
            forms = [f for f in confirmation.forms if 'comment' in f['fields'] and 'submit' in f['fields']]
            if forms:
                if len(forms) != 1 or forms[0]['method'] != 'post':
                    raise Error('Unerwartetes Anmeldeformular.')
                form = forms[0]
                # Do not submit privileged forms that can register another user.
                if 'user_id' in form['fields'] or 'angeltype_id' in form['fields']:
                    raise Error('Privilegiertes Anmeldeformular wird nicht unterstützt.')
                logger.info('Submitting signup form shift=%s angel_type=%s', job.shift, role)
                response = client.page(form['url'], dict(form['fields'], submit='1', comment=''))
                logger.info('Signup response received shift=%s login_required=%s; verifying own shifts',
                            job.shift, response.login)
            elif any('user_id' in f['fields'] for f in confirmation.forms):
                raise Error('Privilegiertes Anmeldeformular wird nicht unterstützt.')
        if is_own_shift(client.authenticated('users?action=view'), job.shift):
            logger.info('Booking verified in own shifts shift=%s', job.shift)
            job.status = 'Booked'
            job.booked = True
            return
        logger.info('Booking unconfirmed shift=%s reason=%s', job.shift,
                    'not present in own shifts after signup' if links else 'no matching signup link')
        job.status = 'Retrying full/unavailable shift at'
    except HTTPError as exc:
        if exc.code not in (429, 500, 502, 503, 504):
            raise Error(f'HTTP {exc.code}: Anfrage abgelehnt.') from exc
        if exc.code == 429:
            delay = max(delay, 60)
        try:
            delay = max(delay, int(exc.headers.get('Retry-After', str(delay))))
        except ValueError:
            pass
        job.status = f'Retrying HTTP {exc.code} at'
    except (URLError, TimeoutError, ConnectionError) as exc:
        logger.warning('Booking network error shift=%s error=%s', job.shift, type(exc).__name__)
        job.status = 'Retrying network error at'
    job.next_at = time.time() + delay


def run(args):
    client = login(args)
    if not getattr(args, 'once', True):
        return run_tui(client, args)
    job = ShiftJob(args.shift, args.angel_type)
    log_added(job)
    while not job.booked:
        attempt(client, args, job)
        if not job.booked:
            print(f'Shift {job.shift}: {job.status}', flush=True)
            wait_until(job.next_at)
    print(f'Erfolg: Du bist für Schicht {job.shift} eingetragen.')
    return 0


def parse_added_shift(value, base):
    """Accept an ID or a shift URL belonging to this session's instance."""
    if re.fullmatch(r'[0-9]+', value) and int(value) > 0:
        return int(value)
    parsed = urlsplit(value)
    query = parse_qs(parsed.query)
    ids = query.get('shift_id', [])
    expected = urljoin(base.rstrip('/') + '/', 'shifts')
    if (parsed.scheme == 'https' and not parsed.username and not parsed.password
            and not parsed.fragment and parsed._replace(query='', fragment='').geturl() == expected
            and query.get('action') == ['view'] and len(ids) == 1
            and re.fullmatch(r'[0-9]+', ids[0]) and int(ids[0]) > 0):
        return int(ids[0])
    raise Error('Enter a positive shift ID or a shift URL from this instance.')


class Removed(Exception):
    """The local job was removed; do not make further requests."""


class ActiveClient:
    def __init__(self, client, removed):
        self.client, self.removed = client, removed

    def __getattr__(self, name):
        method = getattr(self.client, name)
        def call(*args, **kwargs):
            if self.removed.is_set():
                raise Removed()
            return method(*args, **kwargs)
        return call


def load_jobs(path, base):
    try:
        with open(path) as file:
            data = json.load(file)
    except FileNotFoundError:
        return []
    if data.get('version') != 1 or data.get('url') != base.rstrip('/') + '/':
        raise Error('State file belongs to another instance or has an unsupported version. Use --state-file.')
    jobs = []
    for value in data['shifts']:
        job = ShiftJob(**value)
        if job.status == 'Waiting until':
            job.status = 'Waiting'
        if (type(job.shift) is not int or job.shift <= 0
                or (job.angel_type is not None and (type(job.angel_type) is not int or job.angel_type <= 0))
                or type(job.next_at) not in (int, float) or not isinstance(job.status, str)
                or any(type(getattr(job, flag)) is not bool for flag in
                       ('booked', 'failed', 'initialized', 'release_retry_pending', 'details_loaded'))
                or (job.release is not None and type(job.release) not in (int, float))
                or not isinstance(job.name, str)
                or any(value is not None and type(value) not in (int, float)
                       for value in (job.starts_at, job.ends_at))
                or any(existing.shift == job.shift for existing in jobs)):
            raise Error('Invalid shift in state file.')
        jobs.append(job)
    return jobs


def save_jobs(path, base, jobs):
    """Atomically replace the local list, without storing session credentials."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(prefix='.angel-booker-', dir=directory)
    try:
        with os.fdopen(fd, 'w') as file:
            json.dump({'version': 1, 'url': base.rstrip('/') + '/',
                       'shifts': [asdict(job) for job in jobs]}, file, indent=2)
            file.write('\n')
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


SORT_COLUMNS = ('Shift', 'Name', 'Shift time', 'Status', 'Next attempt')


def sort_jobs(jobs, column):
    def key(job):
        value = (job.shift, job.name.casefold() or None, job.starts_at,
                 job.status.casefold(),
                 job.next_at if not job.booked and not job.failed and job.next_at else None)[column]
        return (value is None, value, job.shift)
    return sorted(jobs, key=key)


def run_tui(client, args):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise Error('The TUI requires a terminal. Use --once for a single shift.')
    jobs = load_jobs(args.state_file, args.url)
    for job in jobs:
        logger.info('Shift restored shift=%s angel_type=%s status=%s next_at=%s',
                    job.shift, job.angel_type, job.status, log_time(job.next_at))
    if args.shift and not any(job.shift == args.shift for job in jobs):
        jobs.append(ShiftJob(args.shift, args.angel_type))
        log_added(jobs[-1])
    save_jobs(args.state_file, args.url, jobs)
    requests, results = queue.Queue(), queue.Queue()
    tokens = []

    def worker():
        while True:
            request = requests.get()
            if request is None:
                return
            job, removed = request
            try:
                active = ActiveClient(client, removed)
                if job.booked or job.next_at > time.time():
                    fetch_shift_details(active, args, job)
                else:
                    attempt(active, args, job)
                    if job.booked and not job.details_loaded:
                        fetch_shift_details(active, args, job)
            except Removed:
                pass
            except Exception as exc:
                job.status = f'Error: {exc}'
                job.failed = True
            results.put((job, removed))

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    def screen(win):
        win.timeout(100)
        busy = None
        selected = 0
        sort_column = 2
        jobs[:] = sort_jobs(jobs, sort_column)
        removed = None
        editing = False
        text = ''
        message = ''
        def put(y, value):
            height, width = win.getmaxyx()
            if 0 <= y < height and width > 1:
                try:
                    win.addnstr(y, 0, value, width - 1)
                except curses.error:
                    pass
        while True:
            selected_shift = jobs[selected].shift if jobs else None
            try:
                completed, finished_token = results.get_nowait()
            except queue.Empty:
                pass
            else:
                # Only the UI thread mutates the displayed job list.
                if not finished_token.is_set():
                    for i, job in enumerate(jobs):
                        if job is busy:
                            jobs[i] = completed
                            break
                    save_jobs(args.state_file, args.url, jobs)
                busy = None
            if busy is None:
                for i, job in enumerate(jobs):
                    if not job.failed and ((not job.booked and job.next_at <= time.time())
                                           or not job.details_loaded):
                        busy = job
                        removed = threading.Event()
                        tokens[:] = [removed]
                        requests.put((replace(job), removed))
                        break
            jobs[:] = sort_jobs(jobs, sort_column)
            selected = next((i for i, job in enumerate(jobs) if job.shift == selected_shift), 0)
            win.erase()
            height, width = win.getmaxyx()
            put(0, 'Angel Booker | a: add | d: remove | r: retry error | arrows: select | < >: sort column | q: quit')
            put(1, args.url)
            shift_width = min(12, max(7, max((len(str(j.shift)) for j in jobs), default=0)))
            next_width = 25 if width >= 110 else 14
            time_width = 25
            remaining = max(20, width - shift_width - time_width - next_width - 15)
            name_width = max(10, remaining * 2 // 5)
            status_width = max(10, remaining - name_width)
            def table_row(marker, shift, name, shift_time, status, next_attempt):
                cells = ((shift, shift_width), (name, name_width), (shift_time, time_width),
                         (status, status_width), (next_attempt, next_width))
                return marker + ' ' + ' | '.join(str(value)[:size].ljust(size) for value, size in cells)
            headers = [label + (' ↑' if i == sort_column else '')
                       for i, label in enumerate(SORT_COLUMNS)]
            put(3, table_row(' ', *headers))
            put(4, '--' + '-+-'.join('-' * size for size in
                                  (shift_width, name_width, time_width, status_width, next_width)))
            visible = max(0, height - 8)
            selected = min(selected, max(0, len(jobs) - 1))
            offset = max(0, selected - max(1, visible) + 1)
            for row, i in enumerate(range(offset, min(len(jobs), offset + visible)), 5):
                job = jobs[i]
                status = 'Checking / booking...' if job is busy else job.status
                next_attempt = '-'
                if job is not busy and job.next_at and not job.booked and not job.failed:
                    next_attempt = datetime.fromtimestamp(job.next_at).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z' if next_width == 25 else '%m-%d %H:%M:%S')
                shift_time = '-'
                if job.starts_at is not None:
                    start = datetime.fromtimestamp(job.starts_at, ZoneInfo(args.timezone))
                    shift_time = start.strftime('%m-%d %H:%M')
                    if job.ends_at is not None:
                        end = datetime.fromtimestamp(job.ends_at, ZoneInfo(args.timezone))
                        shift_time += ' - ' + end.strftime('%H:%M' if start.date() == end.date() else '%m-%d %H:%M')
                put(row, table_row('>' if i == selected else ' ', job.shift,
                                   job.name or '-', shift_time, status, next_attempt))
            if not jobs:
                put(5, 'No shifts yet. Press a to add one.')
            put(height - 2, 'Shift ID or URL [optional: space + role ID]: ' + text if editing else message)
            put(height - 1, 'Enter: add | Esc: cancel' if editing else f'{len(jobs)} shifts | {sum(j.booked for j in jobs)} booked')
            win.refresh()
            try:
                key = win.get_wch()
            except curses.error:
                continue
            if editing:
                if key == '\x1b':
                    editing = False
                elif key in ('\n', '\r', curses.KEY_ENTER):
                    try:
                        parts = text.strip().split()
                        if not 1 <= len(parts) <= 2:
                            raise Error('Enter a shift ID or URL, optionally followed by a role ID.')
                        shift = parse_added_shift(parts[0], args.url)
                        role = int(parts[1]) if len(parts) == 2 else args.angel_type
                        if role is not None and role <= 0:
                            raise Error('Role ID must be positive.')
                        if any(j.shift == shift for j in jobs):
                            raise Error('This shift is already in the list.')
                        jobs.append(ShiftJob(shift, role))
                        save_jobs(args.state_file, args.url, jobs)
                        log_added(jobs[-1])
                        selected = len(jobs) - 1
                        editing, text, message = False, '', 'Shift added.'
                    except (Error, ValueError) as exc:
                        message = str(exc)
                        editing = False
                elif key in ('\b', '\x7f', curses.KEY_BACKSPACE):
                    text = text[:-1]
                elif isinstance(key, str) and key.isprintable():
                    text += key
            elif key in ('q', 'Q'):
                return 0
            elif key in ('d', 'D') and jobs:
                job = jobs.pop(selected)
                logger.info('Shift removed locally shift=%s', job.shift)
                if job is busy:
                    removed.set()
                save_jobs(args.state_file, args.url, jobs)
                message = f'Shift {job.shift} removed locally. No booking cancelled.'
                selected = min(selected, max(0, len(jobs) - 1))
            elif key in ('r', 'R') and jobs and jobs[selected].failed:
                logger.info('Manual retry queued shift=%s', jobs[selected].shift)
                jobs[selected].failed = False
                jobs[selected].next_at = 0
                jobs[selected].status = 'Queued'
                save_jobs(args.state_file, args.url, jobs)
            elif key in ('a', 'A'):
                editing, text = True, ''
            elif key in ('<', '>'):
                sort_column = (sort_column + (1 if key == '>' else -1)) % len(SORT_COLUMNS)
            elif key == curses.KEY_DOWN:
                selected = min(selected + 1, len(jobs) - 1)
            elif key == curses.KEY_UP:
                selected = max(0, selected - 1)
    try:
        return curses.wrapper(screen)
    finally:
        for token in tokens:
            token.set()
        requests.put(None)


def main():
    p = argparse.ArgumentParser(description='Verwaltet und bucht Engelsystem-Schichten in einer dauerhaften TUI.')
    target = p.add_mutually_exclusive_group()
    target.add_argument('--shift', type=int)
    target.add_argument('--shift-url', help='Vollständige URL der Schichtseite; bestimmt Instanz und Schicht-ID')
    p.add_argument('--state-file', default='shifts.json', help='Lokale TUI-Schichtliste (Standard: shifts.json)')
    p.add_argument('--log-file', default='angel-booker.log', help='Logdatei (Standard: angel-booker.log)')
    p.add_argument('--once', action='store_true', help='Eine Schicht buchen und danach beenden (ohne TUI)')
    p.add_argument('--url', default=os.environ.get('ANGEL_URL', 'https://engel.events.ccc.de/'), help='Instanz-URL (oder ANGEL_URL; Standard: https://engel.events.ccc.de/)')
    p.add_argument('--user', default=os.environ.get('ANGEL_USER'))
    p.add_argument('--cookies', default='cookies', help='Cookie-Datei zum Laden und Speichern (Standard: cookies)')
    p.add_argument('--angel-type', type=int, help='Engeltyp bei mehreren möglichen Rollen')
    p.add_argument('--api-key', default=os.environ.get('ANGEL_API_KEY'), help='Optional; bevorzugt ANGEL_API_KEY verwenden')
    p.add_argument('--timezone', default='Europe/Berlin', help='Zeitzone der Instanz (Standard: Europe/Berlin)')
    args = p.parse_args()
    if args.shift_url:
        parsed = urlsplit(args.shift_url)
        query = parse_qs(parsed.query, keep_blank_values=True)
        ids = query.get('shift_id', [])
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username
                or parsed.password or parsed.fragment
                or not parsed.path.rstrip('/').endswith('/shifts')
                or query.get('action') != ['view'] or len(ids) != 1
                or not re.fullmatch(r'[0-9]+', ids[0])):
            p.error('--shift-url muss eine HTTPS-Schicht-URL mit action=view und shift_id sein')
        args.shift = int(ids[0])
        args.url = parsed._replace(path=parsed.path.rstrip('/')[:-len('shifts')], query='', fragment='').geturl()
    if not args.url or urlsplit(args.url).scheme != 'https' or not urlsplit(args.url).hostname:
        p.error('--url bzw. ANGEL_URL muss eine HTTPS-URL sein')
    if urlsplit(args.url).username or urlsplit(args.url).password or urlsplit(args.url).query or urlsplit(args.url).fragment:
        p.error('URL darf keine Zugangsdaten, Query oder Fragment enthalten')
    if args.once and args.shift is None:
        p.error('--once benötigt --shift oder --shift-url')
    if (args.shift is not None and args.shift <= 0) or (args.angel_type is not None and args.angel_type <= 0):
        p.error('IDs müssen positiv sein')
    try:
        ZoneInfo(args.timezone)
        configure_logging(args.log_file)
        logger.info('Booker started instance=%s mode=%s', args.url, 'once' if args.once else 'tui')
        result = run(args)
        logger.info('Booker stopped exit_code=%s', result)
        return result
    except KeyboardInterrupt:
        logger.info('Booker interrupted')
        print('\nAbgebrochen.', file=sys.stderr)
        return 130
    except (Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f'Fehler: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
