"""LinkedIn and X posting for Trigger: confidential OAuth, tokens only in the scoped vault.

Official references (checked 7 Dec 2026):
- LinkedIn Posts API: POST https://api.linkedin.com/rest/posts, headers
  Linkedin-Version (YYYYMM) and X-Restli-Protocol-Version 2.0.0; 201 with the
  post URN in x-restli-id. Member posts need w_member_social; organization
  posts need w_organization_social and an ADMINISTRATOR/CONTENT_ADMIN role.
  Commentary is "little text": reserved characters are escaped with a backslash.
- X: OAuth 2.0 authorization code with PKCE at https://x.com/i/oauth2/authorize,
  token/revoke at https://api.x.com/2/oauth2/{token,revoke} with HTTP Basic for a
  confidential client; offline.access gives a refresh token that rotates on use.
  POST https://api.x.com/2/tweets {"text"} returns data.id.

- TikTok (Content Posting API, direct post): Login Kit authorize at
  https://www.tiktok.com/v2/auth/authorize/ with client_key; token, refresh (may
  rotate) and revoke at https://open.tiktokapis.com/v2/oauth/{token,revoke}/.
  creator_info/query gives the privacy levels the account allows; video/init with
  FILE_UPLOAD returns publish_id and upload_url; chunks (5-64 MB, the last up to
  128 MB) are PUT with Content-Range (206 more, 201 done); status/fetch reports
  PUBLISH_COMPLETE with publicaly_available_post_id, or FAILED with fail_reason.
  Until TikTok audits the app, posts are visible to the creator only.
- YouTube Data API v3: Google OAuth (offline access) with youtube.upload and
  youtube.readonly; channels?mine=true names the channel; videos.insert by the
  resumable protocol (session URI in Location, 308 with Range while incomplete,
  "bytes */N" asks how far it got, 404 means start again). Title at most 100 and
  description at most 5000 characters, neither with < or >.

A connection is one account per tenant and network (a LinkedIn member or one of
its pages; the X account that consented). Posts bind to that account and the
connection generation at approval, like Facebook and Google Business Profile.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import re
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode
from uuid import uuid4

import trigger_media
from fastapi import HTTPException
from trigger_google import Google, GoogleFailure
from trigger_marketing_contract import AUDIENCES, utc_now
from vault import open_seal, seal

NETWORKS = ('linkedin', 'x', 'tiktok', 'youtube')
LINKEDIN_VERSION = '202611'
LINKEDIN_API = 'https://api.linkedin.com/'
X_API = 'https://api.x.com/2/'
TIKTOK_API = 'https://open.tiktokapis.com/v2/'
YOUTUBE_API = 'https://www.googleapis.com/youtube/v3/'
YOUTUBE_UPLOAD = 'https://www.googleapis.com/upload/youtube/v3/videos'
VIDEO_CHECKS = 30  # Once a minute while TikTok processes the upload: at most half an hour.
TIKTOK_SINGLE = 64_000_000  # Up to this size one chunk; above it 10 MB chunks.
TIKTOK_CHUNK = 10_000_000
YOUTUBE_CHUNK = 32 * 256 * 1024  # 8 MiB, a multiple of 256 KiB as the resumable protocol asks.
CONFIG = {
    'linkedin': {
        'auth': 'https://www.linkedin.com/oauth/v2/authorization',
        'token': 'https://www.linkedin.com/oauth/v2/accessToken',
        'revoke': 'https://www.linkedin.com/oauth/v2/revoke',
        'redirect': 'https://app.tervory.com/oauth/trigger-linkedin/callback',
        'scopes': ('openid', 'profile', 'w_member_social'),
        'page_scopes': ('w_organization_social', 'r_organization_admin'),
        'env': ('TRIGGER_LINKEDIN_CLIENT_ID', 'TRIGGER_LINKEDIN_CLIENT_SECRET'),
    },
    'x': {
        'auth': 'https://x.com/i/oauth2/authorize',
        'token': X_API + 'oauth2/token',
        'revoke': X_API + 'oauth2/revoke',
        'redirect': 'https://app.tervory.com/oauth/trigger-x/callback',
        'scopes': ('tweet.read', 'tweet.write', 'users.read', 'offline.access'),
        'page_scopes': (),
        'env': ('TRIGGER_X_CLIENT_ID', 'TRIGGER_X_CLIENT_SECRET'),
    },
    'tiktok': {
        'auth': 'https://www.tiktok.com/v2/auth/authorize/',
        'token': TIKTOK_API + 'oauth/token/',
        'revoke': TIKTOK_API + 'oauth/revoke/',
        'redirect': 'https://app.tervory.com/oauth/trigger-tiktok/callback',
        'scopes': ('user.info.basic', 'video.publish'),
        'page_scopes': (),
        'env': ('TRIGGER_TIKTOK_CLIENT_KEY', 'TRIGGER_TIKTOK_CLIENT_SECRET'),
    },
    'youtube': {
        'auth': 'https://accounts.google.com/o/oauth2/v2/auth',
        'token': 'https://oauth2.googleapis.com/token',
        'revoke': 'https://oauth2.googleapis.com/revoke',
        'redirect': 'https://app.tervory.com/oauth/trigger-youtube/callback',
        'scopes': ('https://www.googleapis.com/auth/youtube.upload', 'https://www.googleapis.com/auth/youtube.readonly'),
        'page_scopes': (),
        'env': ('TRIGGER_YOUTUBE_CLIENT_ID', 'TRIGGER_YOUTUBE_CLIENT_SECRET'),
    },
}
LITTLE_TEXT = re.compile(r'([\\|{}@\[\]()<>#*_~])')
PERSON = re.compile(r'urn:li:person:[A-Za-z0-9_-]{1,100}')
ORGANIZATION = re.compile(r'urn:li:organization:[0-9]{1,30}')
POST_URN = re.compile(r'urn:li:(?:share|ugcPost):[0-9]{1,40}')
X_ID = re.compile(r'[0-9]{1,30}')
OPEN_ID = re.compile(r'[A-Za-z0-9_.-]{1,100}')
CHANNEL_ID = re.compile(r'UC[A-Za-z0-9_-]{22}')
VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}')
PUBLISH_ID = re.compile(r'[A-Za-z0-9_.~-]{1,64}')


def context(tenant, network, purpose):
    return f'trigger:{network}:v1:{tenant}:{purpose}'


def pages_enabled():
    return os.environ.get('TRIGGER_LINKEDIN_PAGES', '').strip().lower() == 'true'


def settings(network):
    ident, secret = CONFIG[network]['env']
    # Literal reads keep every setting visible to the settings inventory.
    if network == 'linkedin':
        values = {'client_id': os.environ.get('TRIGGER_LINKEDIN_CLIENT_ID', ''),
                  'client_secret': os.environ.get('TRIGGER_LINKEDIN_CLIENT_SECRET', '')}
    elif network == 'x':
        values = {'client_id': os.environ.get('TRIGGER_X_CLIENT_ID', ''),
                  'client_secret': os.environ.get('TRIGGER_X_CLIENT_SECRET', '')}
    elif network == 'tiktok':
        values = {'client_id': os.environ.get('TRIGGER_TIKTOK_CLIENT_KEY', ''),
                  'client_secret': os.environ.get('TRIGGER_TIKTOK_CLIENT_SECRET', '')}
    else:
        values = {'client_id': os.environ.get('TRIGGER_YOUTUBE_CLIENT_ID', ''),
                  'client_secret': os.environ.get('TRIGGER_YOUTUBE_CLIENT_SECRET', '')}
    if not all(values.values()):
        raise HTTPException(503, {'missing_settings': [env for key, env in (('client_id', ident), ('client_secret', secret)) if not values[key]]})
    return values


def scopes(network):
    config = CONFIG[network]
    return config['scopes'] + (config['page_scopes'] if network == 'linkedin' and pages_enabled() else ())


def little_text(text):
    return LITTLE_TEXT.sub(r'\\\1', text)


def credential(value):
    if not isinstance(value, str) or not value or len(value) > 16000 or any(c.isspace() for c in value):
        raise SocialFailure(502)
    return value


def scrub(message, redactions):
    if not isinstance(message, str):
        return None
    for value in redactions:
        if isinstance(value, str) and value:
            message = message.replace(value, '')
    message = re.sub(r'https?://\S+|(?:access_token|refresh_token|client_secret|code)\s*[=:]\s*\S+', '', message, flags=re.IGNORECASE)
    return ''.join(c for c in message if c.isprintable())[:2000]


def check_network(network):
    if network not in NETWORKS:
        raise HTTPException(404)


class SocialFailure(GoogleFailure):
    pass


class Social(Google):
    def result(self, response, redactions=(), *, may_have_sent=False):
        try:
            data = response.json() if response.content else {}
        except ValueError:
            raise SocialFailure(502, uncertain=may_have_sent) from None
        error = data.get('error') if isinstance(data, dict) else None
        if response.is_success:
            if not isinstance(data, dict):
                raise SocialFailure(502, uncertain=may_have_sent)
            if isinstance(error, dict) and error.get('code') not in (None, 'ok'):
                # TikTok reports some refusals (daily caps, bans) inside a 200.
                status = 429 if error.get('code') == 'rate_limit_exceeded' else 400
                raise SocialFailure(status, scrub(error.get('message') or str(error.get('code')), redactions))
            return data
        message = None
        if isinstance(data, dict):
            # LinkedIn: {"message"}; X: {"detail"} or {"errors":[{"message"}]}; OAuth: {"error_description"};
            # TikTok and Google: {"error": {"message"}}.
            errors = data.get('errors')
            first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
            nested = error if isinstance(error, dict) else {}
            message = next((m for m in (data.get('detail'), data.get('message'), first.get('message'),
                                        nested.get('message'), data.get('error_description')) if isinstance(m, str) and m), None)
        # A structured 4xx is a known refusal. A 5xx after a POST may have published.
        uncertain = may_have_sent and (response.status_code >= 500 or not isinstance(data, dict))
        raise SocialFailure(response.status_code, scrub(message, redactions), uncertain=uncertain)

    async def connection(self, tenant, network, *, conn=None, lock=False):
        if lock:
            return await conn.fetchrow('SELECT * FROM tank.trigger_social_connections WHERE tenant_id=$1 AND network=$2 FOR UPDATE', tenant, network)
        return await (conn or self.pool).fetchrow('SELECT * FROM tank.trigger_social_connections WHERE tenant_id=$1 AND network=$2', tenant, network)

    async def connect(self, actor, network):
        check_network(network)
        config, app = CONFIG[network], settings(network)
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(state.encode()).hexdigest()
        generation = uuid4()
        sealed_state = seal({'generation': str(generation), 'verifier': verifier}, context(actor.tenant_id, network, 'state:' + digest))
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute('''INSERT INTO tank.trigger_social_connections(tenant_id,network,generation,status,user_id)
                VALUES($1,$2,$3,'disconnected',$4) ON CONFLICT DO NOTHING''', actor.tenant_id, network, generation, actor.user_id)
            current = await self.connection(actor.tenant_id, network, conn=conn, lock=True)
            if current['sealed']:
                await self.revoke(actor.tenant_id, network, current['generation'], current['sealed'])
            await conn.execute("""UPDATE tank.trigger_social_connections SET generation=$3,sealed=NULL,status='disconnected',
                account_id=NULL,account_name=NULL,expires_at=NULL,user_id=$4,updated_at=now() WHERE tenant_id=$1 AND network=$2""",
                actor.tenant_id, network, generation, actor.user_id)
            await conn.execute('DELETE FROM tank.trigger_social_states WHERE tenant_id=$1 AND network=$2', actor.tenant_id, network)
            await conn.execute('''INSERT INTO tank.trigger_social_states(tenant_id,network,state_hash,user_id,generation,sealed,expires_at)
                VALUES($1,$2,$3,$4,$5,$6,$7)''', actor.tenant_id, network, digest, actor.user_id, generation, sealed_state,
                utc_now() + timedelta(minutes=10))
        params = {'response_type': 'code', 'client_id': app['client_id'], 'redirect_uri': config['redirect'],
                  'scope': ' '.join(scopes(network)), 'state': state}
        if network == 'tiktok':
            params['client_key'] = params.pop('client_id')
            params['scope'] = ','.join(scopes(network))
        if network == 'youtube':
            params.update(access_type='offline', prompt='consent')  # A refresh token on every consent.
        if network == 'x':
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
            params.update(code_challenge=challenge, code_challenge_method='S256')
        return {'url': config['auth'] + '?' + urlencode(params, quote_via=quote)}

    async def _token(self, network, form, redactions):
        config, app = CONFIG[network], settings(network)
        if network == 'x':
            basic = base64.b64encode(f"{app['client_id']}:{app['client_secret']}".encode()).decode()
            response = await self.http('POST', config['token'], data=form, headers={'Authorization': 'Basic ' + basic})
        elif network == 'tiktok':
            response = await self.http('POST', config['token'], data={**form, 'client_key': app['client_id'],
                                                                      'client_secret': app['client_secret']})
        else:
            response = await self.http('POST', config['token'], data={**form, **app})
        data = self.result(response, (*redactions, app['client_secret']))
        token = credential(data.get('access_token'))
        refresh = data.get('refresh_token')
        expires = data.get('expires_in')
        if not isinstance(expires, int) or not 0 < expires <= 10 ** 8:
            raise SocialFailure(502)
        bundle = {'access_token': token, 'expires_at': (utc_now() + timedelta(seconds=expires)).isoformat()}
        if refresh is not None:
            bundle['refresh_token'] = credential(refresh)
        if network == 'tiktok':
            open_id = data.get('open_id')
            if not isinstance(open_id, str) or not OPEN_ID.fullmatch(open_id):
                raise SocialFailure(502)
            bundle['open_id'] = open_id
        return bundle

    async def _call(self, network, token, method, url, *, may_have_sent=False, redactions=(), headers=None, **kwargs):
        if network == 'linkedin':
            headers = {'Linkedin-Version': LINKEDIN_VERSION, 'X-Restli-Protocol-Version': '2.0.0', **(headers or {})}
        response = await self.http(method, url, may_have_sent=may_have_sent,
                                   headers={'Authorization': 'Bearer ' + token, **(headers or {})}, **kwargs)
        return response, self.result(response, (token, settings(network)['client_secret'], *redactions), may_have_sent=may_have_sent)

    async def _owner(self, network, token, bundle=None):
        if network == 'tiktok':
            info = await self._creator(token)
            name = info.get('creator_username')
            return bundle['open_id'], '@' + name if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.]{1,24}', name) else 'TikTok account'
        if network == 'youtube':
            _, data = await self._call(network, token, 'GET', YOUTUBE_API + 'channels', params={'part': 'snippet', 'mine': 'true'})
            items = data.get('items')
            channel = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None
            if channel is None:
                raise SocialFailure(409, 'This Google account has no YouTube channel.')
            if not CHANNEL_ID.fullmatch(str(channel.get('id', ''))):
                raise SocialFailure(502)
            snippet = channel.get('snippet') if isinstance(channel.get('snippet'), dict) else {}
            return channel['id'], scrub(snippet.get('title'), (token,)) or 'YouTube channel'
        if network == 'linkedin':
            _, data = await self._call(network, token, 'GET', LINKEDIN_API + 'v2/userinfo')
            sub = data.get('sub')
            account = 'urn:li:person:' + sub if isinstance(sub, str) else ''
            if not PERSON.fullmatch(account):
                raise SocialFailure(502)
            return account, scrub(data.get('name'), (token,)) or 'LinkedIn member'
        _, data = await self._call(network, token, 'GET', X_API + 'users/me')
        user = data.get('data')
        if not isinstance(user, dict) or not X_ID.fullmatch(str(user.get('id', ''))):
            raise SocialFailure(502)
        username = user.get('username')
        name = '@' + username if isinstance(username, str) and re.fullmatch(r'[A-Za-z0-9_]{1,15}', username) else 'X account'
        return user['id'], name

    async def callback(self, actor, network, state, code, error=None):
        check_network(network)
        digest = hashlib.sha256(state.encode()).hexdigest()
        row = await self.pool.fetchrow('''UPDATE tank.trigger_social_states SET consumed_at=now()
            WHERE tenant_id=$1 AND network=$2 AND state_hash=$3 AND user_id=$4 AND consumed_at IS NULL AND expires_at>now()
            RETURNING sealed,generation''', actor.tenant_id, network, digest, actor.user_id)
        if row is None or error or not code:
            raise HTTPException(409)
        saved = open_seal(row['sealed'], context(actor.tenant_id, network, 'state:' + digest))
        if saved.get('generation') != str(row['generation']):
            raise HTTPException(409)
        form = {'grant_type': 'authorization_code', 'code': code, 'redirect_uri': CONFIG[network]['redirect']}
        if network == 'x':
            form['code_verifier'] = saved['verifier']
        bundle = await self._token(network, form, (code, saved['verifier']))
        account, name = await self._owner(network, bundle['access_token'], bundle)
        bundle['owner'] = account
        encrypted = seal(bundle, context(actor.tenant_id, network, str(row['generation'])))
        async with self.pool.acquire() as conn, conn.transaction():
            current = await self.connection(actor.tenant_id, network, conn=conn, lock=True)
            valid = await conn.fetchval('''SELECT 1 FROM tank.trigger_social_states WHERE tenant_id=$1 AND network=$2
                AND state_hash=$3 AND consumed_at IS NOT NULL''', actor.tenant_id, network, digest)
            if not valid or not current or current['sealed'] or current['generation'] != row['generation']:
                raise HTTPException(409)
            await conn.execute("""UPDATE tank.trigger_social_connections SET sealed=$4,status='connected',user_id=$5,
                account_id=$6,account_name=$7,expires_at=$8,updated_at=now() WHERE tenant_id=$1 AND network=$2 AND generation=$3""",
                actor.tenant_id, network, row['generation'], encrypted, actor.user_id, account, name,
                datetime.fromisoformat(bundle['expires_at']))
            await conn.execute('DELETE FROM tank.trigger_social_states WHERE tenant_id=$1 AND network=$2', actor.tenant_id, network)
        return {'status': 'connected', 'network': network, 'account_id': account, 'account_name': name}

    async def bundle(self, tenant, network, *, conn=None):
        row = await self.connection(tenant, network, conn=conn)
        if row is None or row['status'] != 'connected' or not row['sealed']:
            raise HTTPException(409)
        return row, open_seal(row['sealed'], context(tenant, network, str(row['generation'])))

    async def fresh(self, tenant, network):
        """Refresh a token close to expiry in its own transaction, before any post claim.

        X rotates the refresh token on every use, so the new one must commit even
        if the publication that follows fails or rolls back.
        """
        async with self.pool.acquire() as conn, conn.transaction():
            row = await self.connection(tenant, network, conn=conn, lock=True)
            if row is None or row['status'] != 'connected' or not row['sealed']:
                return
            bundle = open_seal(row['sealed'], context(tenant, network, str(row['generation'])))
            if datetime.fromisoformat(bundle['expires_at']) > utc_now() + timedelta(minutes=10):
                return
            if not bundle.get('refresh_token'):
                return  # The post fails with the network's own refusal; the client reconnects.
            renewed = await self._token(network, {'grant_type': 'refresh_token', 'refresh_token': bundle['refresh_token']},
                                        tuple(v for v in bundle.values() if isinstance(v, str)))
            renewed.setdefault('refresh_token', bundle['refresh_token'])
            bundle.update(renewed)
            await conn.execute('''UPDATE tank.trigger_social_connections SET sealed=$4,expires_at=$5,updated_at=now()
                WHERE tenant_id=$1 AND network=$2 AND generation=$3''', tenant, network, row['generation'],
                seal(bundle, context(tenant, network, str(row['generation']))), datetime.fromisoformat(bundle['expires_at']))

    async def accounts(self, tenant, network, *, conn=None):
        check_network(network)
        row, bundle = await self.bundle(tenant, network, conn=conn)
        owner = bundle.get('owner')
        choices = [{'account_id': owner, 'name': row['account_name'] if row['account_id'] == owner else None}]
        if network != 'linkedin' or not pages_enabled():
            return choices
        token = credential(bundle.get('access_token'))
        _, data = await self._call(network, token, 'GET', LINKEDIN_API + 'rest/organizationAcls',
                                   params={'q': 'roleAssignee', 'state': 'APPROVED', 'count': 100})
        elements = data.get('elements')
        if not isinstance(elements, list):
            raise SocialFailure(502)
        for item in elements[:100]:
            if not isinstance(item, dict) or item.get('role') not in {'ADMINISTRATOR', 'CONTENT_ADMINISTRATOR'}:
                continue
            urn = item.get('organization')
            if not isinstance(urn, str) or not ORGANIZATION.fullmatch(urn):
                raise SocialFailure(502)
            _, org = await self._call(network, token, 'GET', LINKEDIN_API + 'rest/organizations/' + urn.rsplit(':', 1)[1])
            choices.append({'account_id': urn, 'name': scrub(org.get('localizedName'), (token,))})
        return choices

    async def select(self, tenant, network, account_id, generation):
        async with self.pool.acquire() as conn, conn.transaction():
            row = await self.connection(tenant, network, conn=conn, lock=True)
            if row is None or row['generation'] != generation or row['status'] != 'connected':
                raise HTTPException(409)
            chosen = next((c for c in await self.accounts(tenant, network, conn=conn) if c['account_id'] == account_id), None)
            if chosen is None:
                raise HTTPException(404)
            await conn.execute('''UPDATE tank.trigger_social_connections SET account_id=$4,account_name=$5,updated_at=now()
                WHERE tenant_id=$1 AND network=$2 AND generation=$3''', tenant, network, generation, account_id,
                chosen['name'] or row['account_name'])
        return {'network': network, 'account_id': account_id, 'name': chosen['name'] or row['account_name'], 'status': 'connected'}

    async def location(self, tenant, network):
        """The bound account, or None when this network is posted by hand."""
        row = await self.connection(tenant, network)
        if row is None or row['status'] != 'connected' or not row['account_id']:
            return None
        return {'location': row['account_id'], 'generation': row['generation']}

    async def publish(self, tenant, network, account, text, *, conn):
        if network in {'tiktok', 'youtube'}:
            raise HTTPException(409)  # Videos go through video().
        row, bundle = await self.bundle(tenant, network, conn=conn)
        if row['account_id'] != account:
            raise HTTPException(409)
        token = credential(bundle.get('access_token'))
        redactions = tuple(v for v in bundle.values() if isinstance(v, str))
        if network == 'linkedin':
            response, _ = await self._call(network, token, 'POST', LINKEDIN_API + 'rest/posts', may_have_sent=True, redactions=redactions,
                json={'author': account, 'commentary': little_text(text), 'visibility': 'PUBLIC',
                      'distribution': {'feedDistribution': 'MAIN_FEED', 'targetEntities': [], 'thirdPartyDistributionChannels': []},
                      'lifecycleState': 'PUBLISHED', 'isReshareDisabledByAuthor': False})
            urn = response.headers.get('x-restli-id', '')
            if not POST_URN.fullmatch(urn):
                raise SocialFailure(502, uncertain=True)
            return {'name': urn, 'searchUrl': 'https://www.linkedin.com/feed/update/' + urn + '/'}
        _, data = await self._call(network, token, 'POST', X_API + 'tweets', may_have_sent=True, redactions=redactions, json={'text': text})
        post = data.get('data')
        ident = post.get('id') if isinstance(post, dict) else None
        if not isinstance(ident, str) or not X_ID.fullmatch(ident):
            raise SocialFailure(502, uncertain=True)
        return {'name': ident, 'searchUrl': 'https://x.com/i/web/status/' + ident}

    async def published(self, tenant, network, account, claimed, *, conn):
        """Posts by the bound account since the claim, to settle an uncertain send."""
        row, bundle = await self.bundle(tenant, network, conn=conn)
        if row['account_id'] != account:
            raise HTTPException(409)
        token = credential(bundle.get('access_token'))
        found = []
        if network == 'linkedin':
            _, data = await self._call(network, token, 'GET', LINKEDIN_API + 'rest/posts',
                                       params={'author': account, 'q': 'author', 'count': 50, 'sortBy': 'CREATED'})
            items = data.get('elements')
            if not isinstance(items, list):
                raise SocialFailure(502)
            for item in items:
                try:
                    created = datetime.fromtimestamp(item['createdAt'] / 1000, UTC)
                    if not POST_URN.fullmatch(item['id']):
                        raise ValueError
                except (KeyError, TypeError, ValueError, OverflowError):
                    raise SocialFailure(502) from None
                found.append({'name': item['id'], 'summary': item.get('commentary'), 'created': created,
                              'searchUrl': 'https://www.linkedin.com/feed/update/' + item['id'] + '/'})
            return found
        start = claimed.astimezone(UTC).replace(microsecond=0).strftime('%Y-%m-%dT%H:%M:%SZ')
        _, data = await self._call(network, token, 'GET', X_API + 'users/' + account + '/tweets',
                                   params={'start_time': start, 'max_results': 100, 'tweet.fields': 'created_at'})
        items = data.get('data', [])
        if not isinstance(items, list):
            raise SocialFailure(502)
        for item in items:
            try:
                created = datetime.fromisoformat(item['created_at'].replace('Z', '+00:00'))
                if not X_ID.fullmatch(item['id']):
                    raise ValueError
            except (KeyError, TypeError, ValueError, AttributeError):
                raise SocialFailure(502) from None
            found.append({'name': item['id'], 'summary': item.get('text'), 'created': created,
                          'searchUrl': 'https://x.com/i/web/status/' + item['id']})
        return found

    async def _creator(self, token, redactions=()):
        _, data = await self._call('tiktok', token, 'POST', TIKTOK_API + 'post/publish/creator_info/query/',
                                   redactions=redactions, headers={'Content-Type': 'application/json; charset=UTF-8'}, content=b'{}')
        info = data.get('data')
        if not isinstance(info, dict):
            raise SocialFailure(502)
        return info

    async def _clear(self, conn, tenant, row):
        await conn.execute('UPDATE tank.trigger_posts SET staged_id=NULL,staged_checks=0 WHERE tenant_id=$1 AND id=$2', tenant, row['id'])

    async def video(self, tenant, row, *, conn):
        """Upload the post's video. Returns the published post, or None while TikTok processes it.

        The upload's id (TikTok publish_id, YouTube session) is kept on the post before
        the last byte is sent, so a lost answer is settled by asking about that upload,
        never by sending the video again.
        """
        network = row['channel']
        connection, bundle = await self.bundle(tenant, network, conn=conn)
        if connection['account_id'] != row['location'] or row['media_type'] != 'video':
            raise HTTPException(409)
        token = credential(bundle.get('access_token'))
        redactions = tuple(v for v in bundle.values() if isinstance(v, str))
        if network == 'youtube':
            return await self._youtube(tenant, row, token, redactions, conn)
        return await self._tiktok(tenant, row, connection, token, redactions, conn)

    async def _tiktok(self, tenant, row, connection, token, redactions, conn):
        json_headers = {'Content-Type': 'application/json; charset=UTF-8'}
        publish_id = row['staged_id']
        if not publish_id:
            level = AUDIENCES['tiktok'].get(row['audience'])
            options = (await self._creator(token, redactions)).get('privacy_level_options')
            if not isinstance(options, list) or level not in options:
                raise SocialFailure(422, 'This TikTok account does not allow that audience for posts. Choose another.')
            async with trigger_media.video(row['media_url']) as file:
                chunk = file.size if file.size <= TIKTOK_SINGLE else TIKTOK_CHUNK
                total = file.size // chunk
                _, data = await self._call('tiktok', token, 'POST', TIKTOK_API + 'post/publish/video/init/', redactions=redactions,
                    headers=json_headers, json={'post_info': {'title': row['text'], 'privacy_level': level},
                                                'source_info': {'source': 'FILE_UPLOAD', 'video_size': file.size,
                                                                'chunk_size': chunk, 'total_chunk_count': total}})
                init = data.get('data') if isinstance(data.get('data'), dict) else {}
                publish_id, upload = init.get('publish_id'), init.get('upload_url')
                if (not isinstance(publish_id, str) or not PUBLISH_ID.fullmatch(publish_id) or not isinstance(upload, str)
                        or not re.fullmatch(r'https://[a-z0-9.-]+\.tiktokapis\.com/[^\s]{1,2000}', upload)):
                    raise SocialFailure(502)
                await conn.execute('UPDATE tank.trigger_posts SET staged_id=$3,staged_checks=0 WHERE tenant_id=$1 AND id=$2',
                                   tenant, row['id'], publish_id)
                for index in range(total):
                    start = index * chunk
                    end = file.size - 1 if index == total - 1 else start + chunk - 1
                    last = index == total - 1
                    try:
                        response = await self.http('PUT', upload, content=await asyncio.to_thread(file.read, start, end), headers={
                            'Content-Type': file.content_type, 'Content-Range': f'bytes {start}-{end}/{file.size}'})
                    except GoogleFailure:
                        if not last:
                            await self._clear(conn, tenant, row)  # Nothing posts before the last chunk.
                        raise  # After the last chunk the status check below settles it.
                    if response.status_code != (201 if last else 206):
                        await self._clear(conn, tenant, row)
                        self.result(response, (*redactions, upload))
                        raise SocialFailure(502)
        _, data = await self._call('tiktok', token, 'POST', TIKTOK_API + 'post/publish/status/fetch/', redactions=redactions,
                                   headers=json_headers, json={'publish_id': publish_id})
        info = data.get('data') if isinstance(data.get('data'), dict) else {}
        status = info.get('status')
        if status == 'PUBLISH_COMPLETE':
            ids = info.get('publicaly_available_post_id')  # TikTok's spelling.
            post = str(ids[0]) if isinstance(ids, list) and ids and re.fullmatch(r'[0-9]{1,30}', str(ids[0])) else None
            user = (connection['account_name'] or '').removeprefix('@')
            url = ('https://www.tiktok.com/@' + user + '/video/' + post) if post and re.fullmatch(r'[A-Za-z0-9_.]{1,24}', user) else None
            return {'name': post or publish_id, 'searchUrl': url}  # A creator-only post has no public id.
        if status in {'PROCESSING_UPLOAD', 'PROCESSING_DOWNLOAD'} and row['staged_checks'] < VIDEO_CHECKS:
            return None
        await self._clear(conn, tenant, row)
        if status == 'FAILED':
            reason = info.get('fail_reason')
            reason = reason.replace('_', ' ') if isinstance(reason, str) and re.fullmatch(r'[a-z_]{1,60}', reason) else 'no reason given'
            raise SocialFailure(422, 'TikTok could not post the video (' + reason + ').')
        if status == 'SEND_TO_USER_INBOX':
            raise SocialFailure(422, 'TikTok sent the video to the creator\'s inbox to finish there.')
        if status in {'PROCESSING_UPLOAD', 'PROCESSING_DOWNLOAD'}:
            raise SocialFailure(422, 'TikTok did not finish processing the video in time.')
        raise SocialFailure(502)

    async def _youtube(self, tenant, row, token, redactions, conn):
        purpose = 'upload:' + str(row['id'])
        session = open_seal(row['staged_id'], context(tenant, 'youtube', purpose))['uri'] if row['staged_id'] else None
        auth = {'Authorization': 'Bearer ' + token}
        async with trigger_media.video(row['media_url']) as file:
            offset = None
            if session:
                # How far did the earlier upload get? A finished one answers with the video.
                response = await self.http('PUT', session, content=b'', headers={**auth, 'Content-Range': f'bytes */{file.size}'})
                if response.status_code in {404, 410}:
                    session = None  # Expired: start again.
                elif response.status_code == 308:
                    offset = received(response)
                else:
                    return uploaded(self.result(response, (*redactions, session)))
            if session is None:
                response = await self.http('POST', YOUTUBE_UPLOAD, params={'uploadType': 'resumable', 'part': 'snippet,status'},
                    headers={**auth, 'X-Upload-Content-Length': str(file.size), 'X-Upload-Content-Type': file.content_type},
                    json={'snippet': {'title': row['media_title'], 'description': row['text'], 'categoryId': '22'},
                          'status': {'privacyStatus': AUDIENCES['youtube'][row['audience']], 'selfDeclaredMadeForKids': False}})
                self.result(response, redactions)
                session = response.headers.get('location', '')
                if not session.startswith(YOUTUBE_UPLOAD + '?') or any(c.isspace() for c in session) or len(session) > 4000:
                    raise SocialFailure(502)
                await conn.execute('UPDATE tank.trigger_posts SET staged_id=$3 WHERE tenant_id=$1 AND id=$2', tenant, row['id'],
                                   seal({'uri': session}, context(tenant, 'youtube', purpose)))
                offset = 0
            while True:
                end = min(offset + YOUTUBE_CHUNK, file.size) - 1
                response = await self.http('PUT', session, content=await asyncio.to_thread(file.read, offset, end), headers={
                    **auth, 'Content-Type': file.content_type, 'Content-Range': f'bytes {offset}-{end}/{file.size}'})
                if response.status_code != 308:
                    return uploaded(self.result(response, (*redactions, session)))
                offset = received(response)
                if offset >= file.size:
                    raise SocialFailure(502)

    def matches(self, network, text, summary):
        return summary == (little_text(text) if network == 'linkedin' else text)

    async def revoke(self, tenant, network, generation, sealed):
        bundle = open_seal(sealed, context(tenant, network, str(generation)))
        app = settings(network)
        token = credential(bundle.get('access_token'))
        if network == 'x':
            basic = base64.b64encode(f"{app['client_id']}:{app['client_secret']}".encode()).decode()
            for value in (bundle.get('refresh_token'), token):
                if value:
                    response = await self.http('POST', CONFIG[network]['revoke'], data={'token': value},
                                               headers={'Authorization': 'Basic ' + basic})
                    self.result(response, (*[v for v in bundle.values() if isinstance(v, str)], app['client_secret']))
            return
        if network == 'tiktok':
            response = await self.http('POST', CONFIG[network]['revoke'], data={'client_key': app['client_id'],
                                        'client_secret': app['client_secret'], 'token': token})
        elif network == 'youtube':
            # Revoking the refresh token ends the whole grant.
            response = await self.http('POST', CONFIG[network]['revoke'], data={'token': bundle.get('refresh_token') or token})
        else:
            response = await self.http('POST', CONFIG[network]['revoke'], data={**app, 'token': token})
        self.result(response, (*[v for v in bundle.values() if isinstance(v, str)], app['client_secret']))

    async def disconnect(self, tenant, network, generation):
        check_network(network)
        async with self.pool.acquire() as conn, conn.transaction():
            row = await self.connection(tenant, network, conn=conn, lock=True)
            if row is None or row['generation'] != generation:
                raise HTTPException(409)
            if row['sealed']:
                await self.revoke(tenant, network, generation, row['sealed'])
            await conn.execute("""UPDATE tank.trigger_social_connections SET sealed=NULL,status='disconnected',
                account_id=NULL,account_name=NULL,expires_at=NULL,updated_at=now() WHERE tenant_id=$1 AND network=$2""", tenant, network)
            await conn.execute('DELETE FROM tank.trigger_social_states WHERE tenant_id=$1 AND network=$2', tenant, network)
        return {'network': network, 'status': 'disconnected'}


def received(response):
    """The next byte YouTube wants, from a 308's Range header (none: nothing yet)."""
    value = response.headers.get('range')
    if value is None:
        return 0
    match = re.fullmatch(r'bytes=0-([0-9]{1,15})', value.strip())
    if not match:
        raise SocialFailure(502)
    return int(match[1]) + 1


def uploaded(data):
    ident = data.get('id')
    if not isinstance(ident, str) or not VIDEO_ID.fullmatch(ident):
        raise SocialFailure(502)
    return {'name': ident, 'searchUrl': 'https://www.youtube.com/watch?v=' + ident}


def view(row):
    """Console projection: never the sealed bundle."""
    if row is None:
        return None
    return {k: row[k] for k in ('network', 'status', 'account_id', 'account_name', 'generation', 'expires_at')}

