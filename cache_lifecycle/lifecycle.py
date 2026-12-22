"""Private, server-owned chat cache keys and a restart-safe invalidation outbox."""
import asyncio
import ipaddress
import logging
import os
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger(__name__)


class Ledger:
    def __init__(self, path):
        self.path = Path(path)

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        os.chmod(self.path, 0o600)
        conn.execute('PRAGMA busy_timeout=10000')
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS cache_chats (
              chat_id TEXT PRIMARY KEY, cache_key TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS cache_providers (
              cache_key TEXT NOT NULL, base_url TEXT NOT NULL, PRIMARY KEY(cache_key, base_url));
            CREATE TABLE IF NOT EXISTS cache_outbox (
              cache_key TEXT NOT NULL, base_url TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
              next_at REAL NOT NULL DEFAULT 0, PRIMARY KEY(cache_key, base_url));
        """)
        return conn

    @staticmethod
    def new_key():
        return 'owui-cache-' + uuid.uuid4().hex

    def bind(self, chat_id, base_url):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO cache_chats(chat_id,cache_key) VALUES (?,?)',
                       (chat_id, self.new_key()))
            key, deleted = db.execute('SELECT cache_key,deleted FROM cache_chats WHERE chat_id=?',
                                      (chat_id,)).fetchone()
            if deleted:
                return None
            db.execute('INSERT OR IGNORE INTO cache_providers VALUES (?,?)', (key, base_url))
            return key

    def retire(self, chat_ids, deleted):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            for chat_id in set(chat_ids):
                row = db.execute('SELECT cache_key,deleted FROM cache_chats WHERE chat_id=?',
                                 (chat_id,)).fetchone()
                if not row:
                    if deleted:
                        db.execute('INSERT INTO cache_chats VALUES (?,?,1)', (chat_id, self.new_key()))
                    continue
                key, already_deleted = row
                if already_deleted:
                    continue
                db.execute('INSERT OR IGNORE INTO cache_outbox(cache_key,base_url) '
                           'SELECT cache_key,base_url FROM cache_providers WHERE cache_key=?', (key,))
                db.execute('DELETE FROM cache_providers WHERE cache_key=?', (key,))
                db.execute('UPDATE cache_chats SET cache_key=?, deleted=? WHERE chat_id=?',
                           (self.new_key(), int(deleted), chat_id))

    def active_ids(self):
        with closing(self.connect()) as db:
            return [row[0] for row in db.execute('SELECT chat_id FROM cache_chats WHERE deleted=0')]

    def due(self, now):
        with closing(self.connect()) as db:
            return db.execute('SELECT cache_key,base_url,attempts FROM cache_outbox '
                              'WHERE next_at<=? ORDER BY next_at LIMIT 64', (now,)).fetchall()

    def acknowledge(self, key, url):
        with closing(self.connect()) as db, db:
            db.execute('DELETE FROM cache_outbox WHERE cache_key=? AND base_url=?', (key, url))

    def retry(self, key, url, attempts, now):
        with closing(self.connect()) as db, db:
            db.execute('UPDATE cache_outbox SET attempts=?,next_at=? WHERE cache_key=? AND base_url=?',
                       (attempts + 1, now + min(300, 2 ** min(attempts, 8)), key, url))


def eligible_url(url):
    """Probe only local literal providers or explicitly opted-in exact base URLs."""
    url = url.rstrip('/')
    allowed = {x.strip().rstrip('/') for x in os.environ.get('TETHYS_NINFER_CACHE_URLS', '').split(',') if x.strip()}
    try:
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or parts.username or parts.password or parts.query or parts.fragment:
            return False
        if url in allowed:
            return True
        # Docker Desktop / host-gateway is the explicitly configured local host.
        # The capability handshake still has to identify NInfer before using it.
        if parts.hostname in ('localhost', 'host.docker.internal'):
            return True
        addr = ipaddress.ip_address(parts.hostname)
        networks = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8',
                    'fc00::/7', '::1/128')
        return any(addr in ipaddress.ip_network(net) for net in networks)
    except ValueError:
        return False


def endpoint(url, action):
    return url.rstrip('/') + '/context-cache/' + action


def ledger():
    from open_webui.env import DATA_DIR
    return Ledger(Path(DATA_DIR) / 'tethys-ninfer-cache.sqlite3')


# Capability is cached only per actual administrator-configured endpoint, not per model
# or user. A negative probe is short-lived so rolling backend upgrades self-enable.
_capabilities = {}
_wake = None


async def supports(url, headers):
    import aiohttp
    if not eligible_url(url):
        return False
    now = time.monotonic()
    prior = _capabilities.get(url)
    if prior and prior[0] > now:
        return prior[1]
    result = False
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session:
            async with session.get(endpoint(url, 'capabilities'), headers=headers, allow_redirects=False) as response:
                if response.status == 200:
                    data = await response.json()
                    result = data.get('implementation') == 'ninfer' and data.get('session_invalidation') == 1
    except Exception:
        pass
    _capabilities[url] = (now + (300 if result else 15), result)
    return result


async def inject(payload, metadata, user, url, headers, *, native_connection=True):
    """Run on the actual outbound Chat Completions call, including native-tool follow-ups."""
    if isinstance(payload.get('prompt_cache_key'), str) and payload['prompt_cache_key'].startswith('owui-cache-'):
        payload.pop('prompt_cache_key', None)
    if not native_connection or not eligible_url(url) or not isinstance(metadata, dict) or not metadata.get('chat_id'):
        return
    if (metadata or {}).get('task'):
        return  # title, tags, query-generation must never advance the conversation lineage
    chat_id = metadata['chat_id']
    if not isinstance(chat_id, str):
        return
    from open_webui.models.chats import Chats
    chat = await Chats.get_chat_metadata_by_id(chat_id)
    if not chat or chat.user_id != user.id:
        return
    auth = {k: v for k, v in headers.items() if k.lower() in ('authorization', 'api-key')}
    if not await supports(url, auth):
        return
    try:
        key = await asyncio.to_thread(ledger().bind, chat_id, url.rstrip('/'))
        # Do not let a browser choose another chat's managed namespace.
        payload.pop('prompt_cache_key', None)
        if key:
            payload['prompt_cache_key'] = key
    except Exception:
        log.exception('Could not allocate private NInfer cache key')


async def retire_chats(chat_ids, *, deleted=False):
    """Called only after the authoritative chat mutation has committed."""
    try:
        await asyncio.to_thread(ledger().retire, list(chat_ids), deleted)
        if _wake is not None:
            _wake.set()
    except Exception:
        # The DB mutation already committed; do not report the successful deletion as failed.
        log.exception('Could not persist NInfer cache invalidation; backend TTL remains the fallback')


async def drain_once(book, resolve, send, now=None):
    now = time.time() if now is None else now
    entries = await asyncio.to_thread(book.due, now)
    # No provider secrets are stored on disk; resolve current server-owned credentials.
    async def deliver(entry):
        key, url, attempts = entry
        try:
            headers = await resolve(url)
            if headers is not None and await send(url, key, headers):
                await asyncio.to_thread(book.acknowledge, key, url)
                return
        except Exception:
            log.debug('NInfer cache invalidation will retry', exc_info=True)
        await asyncio.to_thread(book.retry, key, url, attempts, now)
    for start in range(0, len(entries), 8):
        await asyncio.gather(*(deliver(entry) for entry in entries[start:start+8]))


async def resolve(url):
    from open_webui.routers.openai import get_openai_runtime_config
    _, urls, keys, configs = await get_openai_runtime_config()
    for i, current in enumerate(urls):
        if current.rstrip('/') != url or not eligible_url(current):
            continue
        key = keys[i] if i < len(keys) else ''
        cfg = configs.get(str(i), configs.get(current, {}))
        if cfg.get('azure') or cfg.get('provider') == 'azure':
            continue
        return {'Authorization': f'Bearer {key}'} if key else {}
    return None


async def send(url, key, headers):
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as session:
        async with session.post(endpoint(url, 'invalidate'), headers=headers,
                                json={'prompt_cache_key': key}, allow_redirects=False) as response:
            if response.status != 200:
                return False
            data = await response.json()
            return data.get('invalidated') is True


async def reconcile(book):
    # Recover a crash between the authoritative DB commit and the local outbox
    # transaction, and deletions outside the ordinary chat routes. A failed
    # database query raises: never treat a DB outage as all chats being deleted.
    from open_webui.internal.db import get_async_db_context
    from open_webui.models.chats import Chat
    from sqlalchemy import select
    ids = await asyncio.to_thread(book.active_ids)
    for start in range(0, len(ids), 256):
        batch = ids[start:start+256]
        async with get_async_db_context() as db:
            present = set((await db.execute(select(Chat.id).where(Chat.id.in_(batch)))).scalars())
        missing = set(batch) - present
        if missing:
            await asyncio.to_thread(book.retire, missing, True)


async def worker():
    global _wake
    _wake = asyncio.Event()
    next_reconcile = 0
    while True:
        _wake.clear()
        try:
            book = ledger()
            if time.monotonic() >= next_reconcile:
                next_reconcile = time.monotonic() + 300
                try:
                    await reconcile(book)
                except Exception:
                    log.exception('Could not reconcile NInfer chat cache; will retry')
            await drain_once(book, resolve, send)
        except Exception:
            log.exception('NInfer cache outbox failed; will retry')
        try:
            await asyncio.wait_for(_wake.wait(), timeout=2)
        except asyncio.TimeoutError:
            pass
