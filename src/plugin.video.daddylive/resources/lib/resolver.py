# -*- coding: utf-8 -*-
"""
Resolve a channel id into a playable HLS source, talking only to the site
(configurable base URL) and to the player domains the site itself embeds.

watch.php?id=N  ->  player page (/stream/, /cast/, ...)  ->  iframe  ->  m3u8
"""
import re
import json
import base64
from urllib.parse import urljoin, urlparse, urlencode, parse_qsl, urlunparse

import requests
from concurrent.futures import ThreadPoolExecutor, as_completed

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36')

PLAYER_PATHS = ['player', 'stream', 'cast', 'watch', 'plus', 'casting', 'hub']
TIMEOUT = (6, 12)          # connect, read


class ResolveError(Exception):
    pass


def origin_of(url):
    u = urlparse(url)
    return '%s://%s' % (u.scheme, u.netloc)


def channel_id_from(value):
    """Channel id with any number of digits, from 'watch.php?id=N' or a bare number."""
    value = str(value or '')
    m = re.search(r'[?&]id=(\d+)', value)
    if m:
        return m.group(1)
    m = re.search(r'stream-(\d+)\.php', value)
    if m:
        return m.group(1)
    m = re.fullmatch(r'\s*(\d+)\s*', value)
    return m.group(1) if m else None


def new_session():
    s = requests.Session()
    s.headers.update({'User-Agent': UA, 'Accept-Language': 'en-US,en;q=0.9'})
    return s


def set_query(url, **params):
    u = urlparse(url)
    q = dict(parse_qsl(u.query, keep_blank_values=True))
    q.update(params)
    return urlunparse(u._replace(query=urlencode(q)))


# ---------------------------------------------------------------- JS helpers
def _unpack_packer(src):
    """Unpack Dean Edwards' p,a,c,k,e,d packer without executing anything."""
    out = []
    rx = re.compile(r"}\('(.*?)',\s*(\d+),\s*(\d+),\s*'(.*?)'\.split\('\|'\)", re.S)
    for payload, radix, count, words in rx.findall(src):
        radix, count, words = int(radix), int(count), words.split('|')

        def to_base(n, b):
            digits = '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'
            s = ''
            while True:
                s = digits[n % b] + s
                n //= b
                if n == 0:
                    return s

        table = {}
        for i in range(count):
            key = to_base(i, radix)
            table[key] = words[i] if i < len(words) and words[i] else key
        payload = payload.replace("\\'", "'")
        out.append(re.sub(r'\b\w+\b', lambda m: table.get(m.group(0), m.group(0)), payload))
    return '\n'.join(out)


def _atob_strings(src):
    out = []
    for b in re.findall(r'atob\(\s*["\']([A-Za-z0-9+/=_-]{16,})["\']\s*\)', src):
        try:
            out.append(base64.b64decode(b + '=' * (-len(b) % 4), altchars=b'-_').decode('utf-8', 'ignore'))
        except Exception:
            pass
    return '\n'.join(out)


def find_m3u8(text, page_url):
    """All m3u8 URLs visible in the HTML/JS of a player page (plain, packed or atob)."""
    blobs = [text, _unpack_packer(text), _atob_strings(text)]
    found = []
    for blob in blobs:
        if not blob:
            continue
        blob = blob.replace('\\/', '/')
        for u in re.findall(r'["\'`]((?:https?:)?//[^"\'`\s<>]+?\.m3u8[^"\'`\s<>]*)["\'`]', blob):
            u = urljoin(page_url, u)
            if u not in found:
                found.append(u)
        for u in re.findall(r'["\'`](/[^"\'`\s<>]+?\.m3u8[^"\'`\s<>]*)["\'`]', blob):
            u = urljoin(page_url, u)
            if u not in found:
                found.append(u)
    return found


def find_iframes(text, page_url):
    out = []
    for src in re.findall(r'<iframe[^>]+src\s*=\s*["\']([^"\']+)["\']', text, re.I):
        if src.startswith('about:') or "' +" in src or '"+' in src:
            continue
        u = urljoin(page_url, src.strip())
        if u.startswith('http') and u not in out:
            out.append(u)
    return out


def find_slug(text, m3u8_url, channel_id):
    m = re.search(r'\bCHANNEL\s*=\s*["\']([A-Za-z0-9_-]+)["\']', text)
    if m:
        return m.group(1)
    m = re.search(r'/(premium\d+)/', m3u8_url)
    if m:
        return m.group(1)
    return 'premium%s' % channel_id


# ------------------------------------------------------------- the resolver
def player_urls(session, base, channel_id, log=lambda m: None):
    watch_url = urljoin(base, 'watch.php?id=%s' % channel_id)
    urls = []
    try:
        r = session.get(watch_url, headers={'Referer': base}, timeout=TIMEOUT)
        log('[resolver] %s -> %s' % (watch_url, r.status_code))
        html_text = r.text
        for u in re.findall(r'data-url\s*=\s*["\']([^"\']+)["\']', html_text):
            u = urljoin(watch_url, u)
            if u not in urls:
                urls.append(u)
        for u in find_iframes(html_text, watch_url):
            if u not in urls:
                urls.append(u)
    except Exception as e:
        log('[resolver] watch page failed: %s' % e)
    # alternative paths, in case the page did not list them
    for p in PLAYER_PATHS:
        u = urljoin(base, '%s/stream-%s.php' % (p, channel_id))
        if u not in urls:
            urls.append(u)
    return watch_url, urls


def fetch_token(session, edge, slug, headers):
    """GET {edge}/api/playlist-token?slug=... -> {'token','ttl','k'}"""
    url = '%s/api/playlist-token?slug=%s' % (edge, slug)
    r = session.get(url, headers=headers, timeout=TIMEOUT)
    if r.status_code != 200:
        raise ResolveError('playlist-token HTTP %s' % r.status_code)
    data = r.json()
    if not data.get('token'):
        raise ResolveError('playlist-token without token: %s' % json.dumps(data)[:200])
    return data


def _probe(session, m3u8, page_url, page_text, channel_id, log):
    """Return a source dict if the m3u8 is reachable (directly or with a token)."""
    org = origin_of(page_url)
    headers = {'Referer': org + '/', 'Origin': org}
    edge_m = re.search(r'\bEDGE\s*=\s*["\'](https?://[^"\']+)["\']', page_text)
    edge = edge_m.group(1).rstrip('/') if edge_m else origin_of(m3u8)
    slug = find_slug(page_text, m3u8, channel_id)
    src = {'m3u8': m3u8, 'headers': headers, 'edge': edge, 'slug': slug,
           'token': None, 'k': None, 'ttl': None, 'player': page_url}
    r = session.get(m3u8, headers=headers, timeout=TIMEOUT)
    log('[resolver] m3u8 %s -> %s' % (m3u8, r.status_code))
    if r.status_code == 200 and r.text.lstrip().startswith('#EXTM3U'):
        return src
    if r.status_code in (401, 403):
        try:
            tok = fetch_token(session, edge, slug, headers)
        except Exception as e:
            log('[resolver] token failed: %s' % e)
            return None
        src.update(token=tok['token'], k=tok.get('k'), ttl=tok.get('ttl'))
        r = session.get(set_query(m3u8, t=tok['token']), headers=headers, timeout=TIMEOUT)
        log('[resolver] m3u8+token -> %s' % r.status_code)
        if r.status_code == 200 and r.text.lstrip().startswith('#EXTM3U'):
            return src
    return None


def _get(session, url, **kw):
    """GET with short timeouts and one retry on connection problems (flaky embed hosts)."""
    kw.setdefault('timeout', TIMEOUT)
    try:
        return session.get(url, **kw)
    except (requests.ConnectionError, requests.Timeout):
        return session.get(url, **kw)


def _try_player(player, watch_url, channel_id, log):
    """One player page -> iframes -> m3u8. Returns (src, errors)."""
    session = new_session()
    errors = []
    try:
        r = _get(session, player, headers={'Referer': watch_url})
        log('[resolver] player %s -> %s' % (player, r.status_code))
        if r.status_code != 200:
            return None, ['%s: HTTP %s' % (player, r.status_code)]
        pages = [(player, r.text)]
        for frame in find_iframes(r.text, player)[:3]:
            try:
                fr = _get(session, frame, headers={'Referer': origin_of(player) + '/'})
                log('[resolver] iframe %s -> %s' % (frame, fr.status_code))
                if fr.status_code == 200:
                    pages.append((frame, fr.text))
                    for sub in find_iframes(fr.text, frame)[:2]:
                        sr = _get(session, sub, headers={'Referer': origin_of(frame) + '/'})
                        if sr.status_code == 200:
                            pages.append((sub, sr.text))
            except Exception as e:
                errors.append('%s: %s' % (frame, e))
        for page_url, text in pages:
            for m3u8 in find_m3u8(text, page_url):
                try:
                    src = _probe(session, m3u8, page_url, text, channel_id, log)
                except Exception as e:
                    errors.append('%s: %s' % (m3u8, e))
                    continue
                if src:
                    src['session'] = session
                    src['player_page'] = player
                    return src, errors
                errors.append('%s: m3u8 refused (%s)' % (page_url, m3u8))
    except Exception as e:
        errors.append('%s: %s' % (player, e))
    return None, errors


def resolve(base, channel_id, session=None, log=lambda m: None, prefer=None):
    """Try every player page of watch.php?id=N in parallel and return the first working source.
    `prefer`: player page tried first on its own (used when renewing an expired URL)."""
    session = session or new_session()
    if not base.endswith('/'):
        base += '/'
    watch_url, players = player_urls(session, base, channel_id, log)
    errors = []
    if prefer:
        src, errs = _try_player(prefer, watch_url, channel_id, log)
        if src:
            return src
        errors += errs
        players = [p for p in players if p != prefer]
    pool = ThreadPoolExecutor(max_workers=min(8, len(players)) or 1)
    try:
        futures = [pool.submit(_try_player, p, watch_url, channel_id, log) for p in players]
        for fut in as_completed(futures):
            src, errs = fut.result()
            errors += errs
            if src:
                return src
    finally:
        pool.shutdown(wait=False)
    raise ResolveError('no playable source for id=%s; ' % channel_id + ' | '.join(errors[-6:]))
