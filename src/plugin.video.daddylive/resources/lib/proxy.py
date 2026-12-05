# -*- coding: utf-8 -*-
"""
Local HTTP proxy (127.0.0.1, free port) that makes the site's HLS playable by Kodi:

  * rewrites the m3u8 so playlists, segments and keys go through the proxy;
  * opens "sealed" playlists (AES-CTR + base64url per segment line);
  * renews the playlist token 50 s before it expires and on 401/403;
  * unwraps segments disguised as PNG / WEBP / TIKTIK* into MPEG-TS;
  * sends the Referer/Origin the web player uses.

Pure Python + requests; AES from script.module.pycryptodome (Cryptodome/Crypto),
falling back to `cryptography` when that is what is installed.
"""
import re
import time
import zlib
import struct
import base64
import threading
from collections import OrderedDict
from urllib.parse import urljoin, urlparse, urlencode, parse_qsl, urlunparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TIMEOUT = 15
RENEW_BEFORE = 50          # seconds before expiry
DEFAULT_TTL = 120
RANGE_PARTS = 4             # parallel range requests per segment
FIRST_CHUNK = 256 * 1024    # first range; also tells the total size
PREFETCH = 3                # newest segments fetched ahead when a playlist is served
SEGMENT_CACHE = 8
SEGMENT_WAIT = 30

# ------------------------------------------------------------------ AES-CTR
try:
    from Cryptodome.Cipher import AES as _AES
    from Cryptodome.Util import Counter as _Counter
except ImportError:
    try:
        from Crypto.Cipher import AES as _AES
        from Crypto.Util import Counter as _Counter
    except ImportError:
        _AES = _Counter = None


def aes_ctr(key, counter16, data):
    if _AES is not None:
        ctr = _Counter.new(128, initial_value=int.from_bytes(counter16, 'big'))
        return _AES.new(key, _AES.MODE_CTR, counter=ctr).decrypt(data)
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    d = Cipher(algorithms.AES(key), modes.CTR(counter16)).decryptor()
    return d.update(data) + d.finalize()


def b64url_decode(s):
    s = s.strip()
    return base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))


def b64url_encode(b):
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode('ascii')


# ---------------------------------------------------------- sealed playlists
_SEALED_LINE = re.compile(r'[A-Za-z0-9_-]{16,}')


def _looks_like_uri(s):
    return s.startswith(('http://', 'https://', '/')) or '.' in s or '?' in s


def _open_line(line, key, seq):
    ct = b64url_decode(line)
    pt = aes_ctr(key, b'\x00' * 8 + struct.pack('>Q', seq), ct)
    try:
        txt = pt.decode('utf-8')
    except UnicodeDecodeError:
        return None
    return txt if _looks_like_uri(txt) and txt.isprintable() else None


def unseal_playlist(text, k):
    """Decrypt sealed segment lines. Counter = 8 zero bytes + BE64(media sequence)."""
    if not k:
        return text
    key = b64url_decode(k) if isinstance(k, str) else k
    m = re.search(r'#EXT-X-MEDIA-SEQUENCE:(\d+)', text)
    msn = int(m.group(1)) if m else 0
    out, idx = [], 0
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith('#'):
            if _SEALED_LINE.fullmatch(s) and not _looks_like_uri(s):
                # per-segment sequence number first, playlist MSN as fallback
                plain = _open_line(s, key, msn + idx) or _open_line(s, key, msn)
                if plain:
                    line = plain
            idx += 1
        out.append(line)
    return '\n'.join(out) + '\n'


# ----------------------------------------------------------- segment unwrap
PNG_SIG = b'\x89PNG\r\n\x1a\n'


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _bytewise_add(x, y, m7, m8):
    """Add two little-endian big ints byte by byte modulo 256 (no carries)."""
    return ((x & m7) + (y & m7)) ^ ((x ^ y) & m8)


def png_pixels(data):
    """Decode the raw (unfiltered) pixel bytes of a non-interlaced PNG, without Pillow."""
    pos, ihdr, idat = 8, None, []
    while pos + 8 <= len(data):
        length, ctype = struct.unpack('>I4s', data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + length]
        if ctype == b'IHDR':
            ihdr = chunk
        elif ctype == b'IDAT':
            idat.append(chunk)
        elif ctype == b'IEND':
            break
        pos += 12 + length
    if ihdr is None:
        raise ValueError('PNG without IHDR')
    w, h, depth, color, _, _, interlace = struct.unpack('>IIBBBBB', ihdr[:13])
    if interlace:
        raise ValueError('interlaced PNG not supported')
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    bpp = max(1, channels * depth // 8)
    stride = (w * channels * depth + 7) // 8
    raw = zlib.decompress(b''.join(idat))

    nbytes = stride
    m7 = int.from_bytes(b'\x7f' * nbytes, 'little')
    m8 = int.from_bytes(b'\x80' * nbytes, 'little')
    full = (1 << (8 * nbytes)) - 1
    rows = []
    prev = bytes(stride)
    prev_int = None
    i = 0
    for _ in range(h):
        f = raw[i]
        line = raw[i + 1:i + 1 + stride]
        i += 1 + stride
        if f == 0:                                   # None (the common case)
            cur = line
            cur_int = None
        elif f == 2:                                 # Up: one big-int add
            if prev_int is None:
                prev_int = int.from_bytes(prev, 'little')
            cur_int = _bytewise_add(int.from_bytes(line, 'little'), prev_int, m7, m8)
            cur = cur_int.to_bytes(nbytes, 'little')
        elif f == 1:                                 # Sub: parallel prefix sum
            x = int.from_bytes(line, 'little')
            shift = bpp
            while shift < stride:
                x = _bytewise_add(x, (x << (8 * shift)) & full, m7, m8)
                shift <<= 1
            cur_int = x
            cur = x.to_bytes(nbytes, 'little')
        elif f == 3:                                 # Average
            c = bytearray(line)
            for j in range(stride):
                left = c[j - bpp] if j >= bpp else 0
                c[j] = (c[j] + ((left + prev[j]) >> 1)) & 0xFF
            cur, cur_int = bytes(c), None
        elif f == 4:                                 # Paeth
            c = bytearray(line)
            for j in range(stride):
                if j >= bpp:
                    a, cc = c[j - bpp], prev[j - bpp]
                else:
                    a = cc = 0
                c[j] = (c[j] + _paeth(a, prev[j], cc)) & 0xFF
            cur, cur_int = bytes(c), None
        else:
            raise ValueError('bad PNG filter %d' % f)
        rows.append(cur)
        prev = cur
        prev_int = cur_int            # None -> computed lazily only if an Up row follows
    return b''.join(rows)


def webp_exif(data):
    """Return the payload of the EXIF chunk of a RIFF/WEBP file."""
    pos = 12
    while pos + 8 <= len(data):
        fourcc = data[pos:pos + 4]
        size = struct.unpack('<I', data[pos + 4:pos + 8])[0]
        if fourcc == b'EXIF':
            return data[pos + 8:pos + 8 + size]
        pos += 8 + size + (size & 1)
    raise ValueError('WEBP without EXIF chunk')


def gunzip_all(data):
    """Decompress one or more concatenated gzip members."""
    out = []
    while data[:2] == b'\x1f\x8b':
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        out.append(d.decompress(data))
        out.append(d.flush())
        if not d.eof:
            break
        data = d.unused_data
    if not out:
        raise ValueError('not gzip')
    return b''.join(out)


def _find_ts(data):
    n = len(data)
    for i in range(min(n, 4096)):
        if data[i] == 0x47 and (i + 188 >= n or data[i + 188] == 0x47) and \
                (i + 376 >= n or data[i + 376] == 0x47):
            return i
    return -1


def unwrap_segment(data, _depth=0):
    """PNG / WEBP / TIKTIK* wrapper -> MPEG-TS. Anything else is returned as is."""
    if _depth > 4:
        return data
    if data[:8] == PNG_SIG:
        return unwrap_segment(png_pixels(data), _depth + 1)
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return unwrap_segment(webp_exif(data), _depth + 1)
    if data[:8] == b'TIKTIKPX':
        n = struct.unpack('>I', data[8:12])[0]
        return _trim_ts(gunzip_all(data[12:12 + n]))
    if data[:10] == b'TIKTIKTSGZ':
        return _trim_ts(gunzip_all(data[10:]))
    if data[:9] == b'TIKTIKRAW':
        return _trim_ts(data[9:])
    if data[:1] == b'\x47':
        return data
    j = data.find(b'TIKTIK', 0, 256)          # e.g. "Exif\0\0" header before the marker
    if j > 0:
        return unwrap_segment(data[j:], _depth + 1)
    j = _find_ts(data)
    return data[j:] if j > 0 else data


def _trim_ts(ts):
    j = _find_ts(ts)
    if j > 0:
        ts = ts[j:]
    return ts[:len(ts) - len(ts) % 188] if len(ts) >= 188 else ts


# ---------------------------------------------------------------- the proxy
def set_query(url, **params):
    u = urlparse(url)
    q = dict(parse_qsl(u.query, keep_blank_values=True))
    q.update(params)
    return urlunparse(u._replace(query=urlencode(q)))


def query_of(url):
    return dict(parse_qsl(urlparse(url).query, keep_blank_values=True))


def token_expiry(token, ttl=None, now=None):
    """Expiry of a token: '<expires>.<hash>', or base64('...|<expires>').<hash>; else ttl."""
    now = now or time.time()
    head = str(token or '').split('.', 1)[0]
    candidates = [head]
    try:
        candidates.append(b64url_decode(head.replace('+', '-').replace('/', '_')).decode('latin-1'))
    except Exception:
        pass
    for c in candidates:
        for num in re.findall(r'\d{10,13}', c):
            exp = int(num)
            if exp > 10 ** 12:            # milliseconds
                exp //= 1000
            if now - 3600 < exp < now + 86400:
                return exp
    return now + (int(ttl) if ttl else DEFAULT_TTL)


class Stream(object):
    """Upstream state for one channel: URLs, headers, token and AES key.

    Two ways to renew an expiring URL token:
      * token API  (src['token'] set): GET {edge}/api/playlist-token -> new t=;
      * re-resolve (any other tokenised URL): `refresher()` scrapes the player page
        again and returns a fresh source; its query parameters replace the old ones.
    """

    TOKEN_KEYS = ('t', 'token', 'st', 'e', 'expires', 'hash', 's')

    def __init__(self, src, session, log=lambda m: None, token_fetcher=None, refresher=None):
        self.session = session
        self.log = log
        self.lock = threading.Lock()
        self.token_fetcher = token_fetcher or self._fetch_token
        self.refresher = refresher
        self.renewals = 0
        self.last_request = time.time()
        self.seg_lock = threading.Lock()
        self.seg_cache = OrderedDict()
        self.inflight = {}
        self._apply_source(src)

    def _apply_source(self, src):
        self.master = src['m3u8']
        self.host = urlparse(self.master).netloc
        self.headers = dict(src.get('headers') or {})
        self.edge = src.get('edge')
        self.slug = src.get('slug')
        self.token_api = bool(src.get('token'))
        self.k = src.get('k')
        self.params = query_of(self.master)
        if self.token_api:
            self.params['t'] = src['token']
            self.expires = token_expiry(src['token'], src.get('ttl'))
        else:
            tok = next((self.params[k] for k in self.TOKEN_KEYS if self.params.get(k)), None)
            self.expires = token_expiry(tok) if tok else 0

    @property
    def token(self):
        return self.params.get('t') or self.params.get('token')

    # -- token
    def _fetch_token(self):
        url = '%s/api/playlist-token?slug=%s' % (self.edge, self.slug)
        r = self.session.get(url, headers=self.headers, timeout=TIMEOUT)
        if r.status_code != 200:
            raise IOError('playlist-token HTTP %s' % r.status_code)
        return r.json()

    def ensure_token(self, force=False):
        with self.lock:
            if not force and (not self.expires or time.time() < self.expires - RENEW_BEFORE):
                return
            if self.token_api:
                data = self.token_fetcher()
                self.params['t'] = data['token']
                if data.get('k'):
                    self.k = data['k']
                self.expires = token_expiry(data['token'], data.get('ttl'))
            elif self.refresher:
                self._apply_source(self.refresher())
            else:
                raise IOError('no way to renew the token')
            self.renewals += 1
            self.log('[proxy] token renewed (expires in %ds)' % int(self.expires - time.time()))

    def _upstream_url(self, url, playlist):
        """Put the current token parameters on a URL of the stream's host."""
        if urlparse(url).netloc != self.host:
            return url
        q = query_of(url)
        new = {k: v for k, v in self.params.items() if k in q or (playlist and self.token_api and k == 't')}
        return set_query(url, **new) if new else url

    def get(self, url, playlist=False, extra_headers=None):
        """GET upstream with the current token; one retry after renewing on 401/403."""
        headers = dict(self.headers, **(extra_headers or {}))
        if playlist:
            try:
                self.ensure_token()
            except Exception as e:
                self.log('[proxy] early renewal failed: %s' % e)
        r = None
        for attempt in (0, 1):
            r = self.session.get(self._upstream_url(url, playlist), headers=headers, timeout=TIMEOUT)
            if r.status_code in (401, 403) and attempt == 0 and (self.token_api or self.refresher):
                self.log('[proxy] %s on %s, renewing token' % (r.status_code, url))
                try:
                    self.ensure_token(force=True)
                except Exception as e:
                    self.log('[proxy] renewal failed: %s' % e)
                    return r
                continue
            return r
        return r

    # -- segments: parallel ranged download + prefetch cache
    def _download(self, url):
        """Download a segment in RANGE_PARTS parallel ranges when the CDN allows it."""
        first = self.get(url, extra_headers={'Range': 'bytes=0-%d' % (FIRST_CHUNK - 1)})
        if first.status_code == 200:
            return first.content
        if first.status_code != 206:
            raise IOError('upstream %s' % first.status_code)
        m = re.search(r'/(\d+)\s*$', first.headers.get('Content-Range', ''))
        total = int(m.group(1)) if m else len(first.content)
        if total <= len(first.content):
            return first.content
        start = len(first.content)
        step = -(-(total - start) // RANGE_PARTS)
        ranges = [(a, min(total, a + step) - 1) for a in range(start, total, step)]
        results = [None] * len(ranges)

        def part(i):
            a, b = ranges[i]
            r = self.get(url, extra_headers={'Range': 'bytes=%d-%d' % (a, b)})
            if r.status_code not in (200, 206):
                raise IOError('range upstream %s' % r.status_code)
            results[i] = r.content if r.status_code == 206 else r.content[a:b + 1]

        threads = [threading.Thread(target=self._guard, args=(part, i, results)) for i in range(len(ranges))]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        if any(not isinstance(x, bytes) for x in results):
            raise IOError('ranged download failed: %r' % [x for x in results if not isinstance(x, bytes)][:1])
        return first.content + b''.join(results)

    @staticmethod
    def _guard(fn, i, results):
        try:
            fn(i)
        except Exception as e:
            results[i] = e

    def fetch_segment(self, url):
        """Unwrapped TS for url: from the prefetch cache, an in-flight download, or now."""
        with self.seg_lock:
            if url in self.seg_cache:
                return self.seg_cache[url]
            ev = self.inflight.get(url)
            owner = ev is None
            if owner:
                ev = self.inflight[url] = threading.Event()
        if not owner:
            ev.wait(SEGMENT_WAIT)
            with self.seg_lock:
                if url in self.seg_cache:
                    return self.seg_cache[url]
            return self.fetch_segment_now(url)
        try:
            return self.fetch_segment_now(url)
        finally:
            with self.seg_lock:
                self.inflight.pop(url, None)
            ev.set()

    def fetch_segment_now(self, url):
        t0 = time.time()
        raw = self._download(url)
        t1 = time.time()
        ts = unwrap_segment(raw)
        self.log('[proxy] segment %d B download %.2fs, unwrap %.3fs' % (len(raw), t1 - t0, time.time() - t1))
        with self.seg_lock:
            self.seg_cache[url] = ts
            while len(self.seg_cache) > SEGMENT_CACHE:
                self.seg_cache.popitem(last=False)
        return ts

    def prefetch(self, urls):
        for url in urls:
            with self.seg_lock:
                if url in self.seg_cache or url in self.inflight:
                    continue
            th = threading.Thread(target=self._prefetch_one, args=(url,))
            th.daemon = True
            th.start()

    def _prefetch_one(self, url):
        try:
            self.fetch_segment(url)
        except Exception as e:
            self.log('[proxy] prefetch failed: %s' % e)

    # -- playlist rewriting
    def rewrite(self, text, playlist_url, base):
        text = unseal_playlist(text, self.k)
        clean_url = re.sub(r'([?&])t=[^&]*&?', r'\1', playlist_url).rstrip('?&')
        out = []
        segments = []
        next_is_playlist = False

        def attr(m):
            kind = m.group(1)
            uri = urljoin(clean_url, m.group(2))
            route = 'key' if kind == 'KEY' else ('seg' if kind == 'MAP' else 'pl')
            return m.group(0).replace(m.group(2), self.local(base, route, uri))

        for line in text.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.startswith('#'):
                if s.startswith('#EXT-X-STREAM-INF'):
                    next_is_playlist = True
                line = re.sub(r'#EXT-X-(KEY|MAP|MEDIA|SESSION-KEY|I-FRAME-STREAM-INF)[^\n]*?URI="([^"]+)"', attr, line)
                out.append(line)
                continue
            uri = urljoin(clean_url, s)
            is_pl = next_is_playlist or urlparse(uri).path.endswith('.m3u8')
            out.append(self.local(base, 'pl' if is_pl else 'seg', uri))
            if not is_pl:
                segments.append(uri)
            next_is_playlist = False
        if segments:
            self.prefetch(segments[-PREFETCH:])
        return '\n'.join(out) + '\n'

    @staticmethod
    def local(base, route, uri):
        ext = {'pl': '.m3u8', 'seg': '.ts', 'key': '.key'}[route]
        return '%s/%s/%s%s' % (base, route, b64url_encode(uri.encode('utf-8')), ext)


def _make_handler(stream):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *a):
            pass

        def _send(self, code, body=b'', ctype='text/plain'):
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-cache')
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            stream.last_request = time.time()
            base = 'http://127.0.0.1:%d' % self.server.server_address[1]
            path = self.path.split('?', 1)[0]
            try:
                if path in ('/live.m3u8', '/index.m3u8'):
                    return self._playlist(stream.master, base)
                m = re.match(r'^/(pl|seg|key)/([A-Za-z0-9_-]+)\.\w+$', path)
                if not m:
                    return self._send(404, b'not found')
                route, uri = m.group(1), b64url_decode(m.group(2)).decode('utf-8')
                if route == 'pl':
                    return self._playlist(uri, base)
                if route == 'key':
                    r = stream.get(uri)
                    if r.status_code != 200:
                        stream.log('[proxy] key upstream %s for %s' % (r.status_code, uri))
                        return self._send(502, ('upstream %s' % r.status_code).encode())
                    return self._send(200, r.content, 'application/octet-stream')
                try:
                    ts = stream.fetch_segment(uri)
                except IOError as e:
                    stream.log('[proxy] segment failed %s: %s' % (uri, e))
                    return self._send(502, str(e).encode())
                return self._send(200, ts, 'video/mp2t')
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                stream.log('[proxy] error on %s: %r' % (self.path, e))
                try:
                    self._send(500, str(e).encode('utf-8', 'ignore'))
                except Exception:
                    pass

        def _playlist(self, url, base):
            r = stream.get(url, playlist=True)
            if r.status_code != 200:
                stream.log('[proxy] playlist upstream %s for %s' % (r.status_code, url))
                return self._send(502, ('upstream %s' % r.status_code).encode())
            body = stream.rewrite(r.text, r.url, base).encode('utf-8')
            self._send(200, body, 'application/vnd.apple.mpegurl')

    return Handler


class LocalProxy(object):
    def __init__(self, stream):
        self.stream = stream
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), _make_handler(stream))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, name='daddylive-proxy')
        self.thread.daemon = True

    @property
    def url(self):
        return 'http://127.0.0.1:%d/live.m3u8' % self.port

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass
