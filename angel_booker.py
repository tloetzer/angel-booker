"""Engelsystem CLI using the regular, CSRF-protected signup flow."""
import argparse
import getpass
import http.cookiejar
import json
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


class Error(Exception):
    pass


class Page(HTMLParser):
    def __init__(self, html, url):
        super().__init__(convert_charrefs=True)
        self.url, self.links, self.forms, self.text = url, [], [], []
        self.form = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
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
        if tag == 'form':
            self.form = None

    def handle_data(self, data):
        self.text.append(data)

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
        page = self.page(path)
        if page.login or urlsplit(page.url).path.rstrip('/').endswith('/login'):
            raise Error('Sitzung abgelaufen. Bitte erneut anmelden bzw. Cookies erneuern.')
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


def run(args):
    client = Client(args.url, args.cookies)
    if not client.has_cookies:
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
        if page.login:
            raise Error('Login fehlgeschlagen.')
    # Verify login and check existing registration before any attempt.
    if is_own_shift(client.authenticated('user-myshifts'), args.shift):
        print(f'Erfolg: Du bist bereits für Schicht {args.shift} eingetragen.')
        return 0
    release = None
    if args.api_key:
        try:
            release = api_release(client, args.api_key, args.shift)
        except (HTTPError, URLError, ValueError, KeyError) as exc:
            print(f'API-Zeitpunkt nicht verfügbar ({type(exc).__name__}); verwende Schichtseite.', file=sys.stderr)
    while True:
        try:
            if is_own_shift(client.authenticated('user-myshifts'), args.shift):
                print(f'Erfolg: Du bist für Schicht {args.shift} eingetragen.')
                return 0
            page = client.authenticated('shifts?' + urlencode({'action': 'view', 'shift_id': args.shift}))
            if not is_shift_url(page.url, args.shift):
                raise Error('Schichtseite nicht gefunden oder kein Zugriff.')
            web_time = web_release(page, args.timezone)
            target = web_time if web_time is not None else release
            release = None
            if target is not None and target > time.time():
                wait_until(target)
                continue
            links = signup_links(page, args.shift, args.angel_type)
            if len(links) > 1:
                ids = [parse_qs(urlsplit(link).query)['angeltype_id'][0] for link in links]
                raise Error('Mehrere Engeltypen verfügbar: ' + ', '.join(ids) + '. Bitte --angel-type angeben.')
            if links:
                confirmation = client.authenticated(links[0])
                forms = [f for f in confirmation.forms if 'comment' in f['fields'] and 'submit' in f['fields']]
                if forms:
                    if len(forms) != 1 or forms[0]['method'] != 'post':
                        raise Error('Unerwartetes Anmeldeformular.')
                    form = forms[0]
                    # Do not submit privileged forms that can register another user.
                    if 'user_id' in form['fields'] or 'angeltype_id' in form['fields']:
                        raise Error('Privilegiertes Anmeldeformular wird nicht unterstützt.')
                    client.page(form['url'], dict(form['fields'], submit='1', comment=''))
                elif any('user_id' in f['fields'] for f in confirmation.forms):
                    raise Error('Privilegiertes Anmeldeformular wird nicht unterstützt.')
            if is_own_shift(client.authenticated('user-myshifts'), args.shift):
                print(f'Erfolg: Du bist für Schicht {args.shift} eingetragen.')
                return 0
            print(f'Schicht {args.shift} derzeit nicht buchbar. Nächste Prüfung in 60 Sekunden.', flush=True)
        except HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504):
                raise Error(f'HTTP {exc.code} bei {urlsplit(exc.url)._replace(query="", fragment="").geturl()}: Anfrage abgelehnt.') from exc
            delay = 60
            try:
                delay = max(delay, int(exc.headers.get('Retry-After', '60')))
            except ValueError:
                pass
            print(f'HTTP {exc.code}; erneuter Versuch in {delay} Sekunden.', flush=True)
            wait_until(time.time() + delay)
            continue
        except (URLError, TimeoutError, ConnectionError):
            # After an uncertain POST, always check registration on the next pass.
            print('Netzwerkfehler; erneute Prüfung in 60 Sekunden.', flush=True)
        wait_until(time.time() + 60)


def main():
    p = argparse.ArgumentParser(description='Wartet auf eine Engelsystem-Schicht und meldet dich an.')
    target = p.add_mutually_exclusive_group(required=True)
    target.add_argument('--shift', type=int)
    target.add_argument('--shift-url', help='Vollständige URL der Schichtseite; bestimmt Instanz und Schicht-ID')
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
    if args.shift <= 0 or (args.angel_type is not None and args.angel_type <= 0):
        p.error('IDs müssen positiv sein')
    try:
        ZoneInfo(args.timezone)
        return run(args)
    except KeyboardInterrupt:
        print('\nAbgebrochen.', file=sys.stderr)
        return 130
    except (Error, OSError, ValueError, KeyError) as exc:
        print(f'Fehler: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
