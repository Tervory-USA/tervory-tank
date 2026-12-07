"""Durable publication claims; no model, paid fallback or ambiguous POST replay."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from tenant_db import tenant_scope
from trigger_google import V4, GoogleFailure
from trigger_marketing import SOCIAL, VIDEO, obj, public
from trigger_marketing_contract import schedulable, utc_now

MAX_ATTEMPTS = 3
INSTAGRAM_CHECKS = 10  # Meta: check a container about once a minute, for no more than 5 minutes (Reels can take longer).


async def receipt(tenant, task, *, conn=None, data=None):
    from trigger_routes import code_receipt
    return await code_receipt(tenant, task, conn=conn, messages=[{"role":"user","content":json.dumps({"action":task,"data":data},default=str)}], content=json.dumps(data,default=str))


class Publisher:
    def __init__(self, marketing):
        self.service, self.pool, self.google = marketing, marketing.pool, marketing.google
        self.meta, self.social = marketing.meta, marketing.social

    async def claim(self, tenant):
        async with self.pool.acquire() as conn, conn.transaction():
            # A process may have died after the platform accepted a POST. Never return
            # that claim to the send queue, including on another Tank instance.
            await conn.execute("""UPDATE tank.trigger_posts SET state='failed',delivery='uncertain',retryable=false,
                retry_at=NULL,updated_at=now() WHERE tenant_id=$1 AND delivery='inflight' AND lease_until<now()""", tenant)
            row = await conn.fetchrow('''SELECT p.* FROM tank.trigger_posts p WHERE tenant_id=$1 AND channel IN ('gbp','facebook','instagram','linkedin','x','tiktok','youtube')
                AND (staged_check_at IS NULL OR staged_check_at<=now())
                AND (channel='gbp' OR EXISTS(SELECT 1 FROM tank.trigger_meta_connections m
                    WHERE channel='facebook' AND m.tenant_id=p.tenant_id AND m.status='connected' AND m.sealed IS NOT NULL
                    AND m.page_id=p.location AND m.generation=p.connection_generation)
                OR EXISTS(SELECT 1 FROM tank.trigger_meta_connections m
                    WHERE channel='instagram' AND media_url IS NOT NULL AND m.tenant_id=p.tenant_id AND m.status='connected'
                    AND m.sealed IS NOT NULL AND m.instagram_id=p.location AND m.generation=p.connection_generation)
                OR EXISTS(SELECT 1 FROM tank.trigger_social_connections s
                    WHERE s.tenant_id=p.tenant_id AND s.network=p.channel AND s.status='connected' AND s.sealed IS NOT NULL
                    AND s.account_id=p.location AND s.generation=p.connection_generation
                    AND (p.channel NOT IN ('tiktok','youtube') OR p.media_type='video')))
                AND delivery='pending' AND planned_at<=now() AND attempts<$2 AND approved_revision=revision
                AND (state='scheduled' OR (state='failed' AND retryable AND retry_at<=now()))
                ORDER BY planned_at,id FOR UPDATE SKIP LOCKED LIMIT 1''', tenant, MAX_ATTEMPTS)
            if row is None:
                return None
            if not schedulable(obj(row['report']), row['channel']):
                await conn.execute("UPDATE tank.trigger_posts SET state='failed',retryable=false WHERE tenant_id=$1 AND id=$2", tenant, row['id'])
                return None
            return await conn.fetchrow("""UPDATE tank.trigger_posts SET delivery='inflight',attempt_id=$3,
                attempts=attempts+1,claimed_at=now(),lease_until=now()+interval '5 minutes',updated_at=now()
                WHERE tenant_id=$1 AND id=$2 RETURNING *""", tenant, row['id'], uuid4())

    async def once(self, tenant):
        claimed = await self.claim(tenant)
        if claimed is None:
            return None
        if claimed['channel'] in SOCIAL:
            try:
                await self.social.fresh(tenant, claimed['channel'])  # Commits a rotated token on its own.
            except GoogleFailure:
                pass  # The send below meets the network's own refusal and records it.
        # The claim is committed BEFORE this transaction/network call. Row locks
        # serialize cancellation/disconnect with the actual platform request.
        async with self.pool.acquire() as conn, conn.transaction():
            if claimed['channel'] in SOCIAL:
                connection = await conn.fetchrow('''SELECT generation,status,account_id AS location FROM tank.trigger_social_connections
                    WHERE tenant_id=$1 AND network=$2 FOR UPDATE''', tenant, claimed['channel'])
            elif claimed['channel'] == 'facebook':
                connection = await conn.fetchrow('SELECT generation,status,page_id AS location FROM tank.trigger_meta_connections WHERE tenant_id=$1 FOR UPDATE', tenant)
            elif claimed['channel'] == 'instagram':
                connection = await conn.fetchrow('SELECT generation,status,instagram_id AS location FROM tank.trigger_meta_connections WHERE tenant_id=$1 FOR UPDATE', tenant)
            else:
                connection = await conn.fetchrow('SELECT * FROM tank.trigger_gbp_connections WHERE tenant_id=$1 FOR UPDATE', tenant)
            row = await self.service.post(tenant, claimed['id'], conn=conn, lock=True)
            if row['attempt_id'] != claimed['attempt_id'] or row['delivery'] != 'inflight':
                return public(row)
            if row['state'] == 'cancelled':
                return public(row)
            try:
                if (not connection or connection['status'] != 'connected'
                        or connection['generation'] != row['connection_generation'] or connection['location'] != row['location']):
                    raise HTTPException(409)
                if row['channel'] in VIDEO or row['channel'] == 'instagram':
                    data = await (self.social.video(tenant, row, conn=conn) if row['channel'] in VIDEO
                                  else self.instagram(tenant, row, conn))
                    if data is None:
                        # Still processing: back to the queue in a minute without using an attempt.
                        row = await conn.fetchrow("""UPDATE tank.trigger_posts SET delivery='pending',attempts=attempts-1,
                            staged_checks=staged_checks+1,staged_check_at=now()+interval '1 minute',updated_at=now()
                            WHERE tenant_id=$1 AND id=$2 RETURNING *""", tenant, row['id'])
                        return public(row)
                elif row['channel'] in SOCIAL:
                    data = await self.social.publish(tenant, row['channel'], row['location'], row['text'], conn=conn)
                elif row['channel'] == 'facebook':
                    data = await self.meta.publish(tenant, row['location'], row['text'], conn=conn)
                else:
                    data = await self.google.request(tenant, 'POST', V4 + row['location'] + '/localPosts',
                                                     conn=conn, json={'topicType': 'STANDARD', 'summary': row['text']})
                name, url = data.get('name'), data.get('searchUrl')
                if row['channel'] == 'gbp' and (not isinstance(name, str) or not name.startswith(row['location']+'/localPosts/')):
                    raise GoogleFailure(502, uncertain=True)
                row = await conn.fetchrow("""UPDATE tank.trigger_posts SET state='published',delivery='done',
                    retryable=false,retry_at=NULL,platform_error=NULL,platform_id=$3,platform_url=$4,published_at=now(),
                    updated_at=now() WHERE tenant_id=$1 AND id=$2 RETURNING *""", tenant, row['id'], name, url)
            except (GoogleFailure, HTTPException) as error:
                retryable = isinstance(error, GoogleFailure) and error.retryable
                uncertain = isinstance(error, GoogleFailure) and error.uncertain
                retry_at = utc_now()+timedelta(seconds=30*2**row['attempts']) if retryable and row['attempts']<MAX_ATTEMPTS else None
                row = await conn.fetchrow("""UPDATE tank.trigger_posts SET state='failed',delivery=$3,
                    platform_error=$4,retryable=$5,retry_at=$6,updated_at=now()
                    WHERE tenant_id=$1 AND id=$2 RETURNING *""", tenant, row['id'], 'uncertain' if uncertain else 'pending',
                    error.message if isinstance(error, GoogleFailure) else None, retryable, retry_at)
            ledger = await receipt(tenant, 'trigger.post.publish', conn=conn, data=public(row))
            await conn.execute('UPDATE tank.trigger_posts SET ledger_id=$3 WHERE tenant_id=$1 AND id=$2', tenant, row['id'], ledger)
            await self.service.event(conn, row, row['attempt_id'], ledger)
            return {**public(row), 'ledger_id': str(ledger)}

    async def instagram(self, tenant, row, conn):
        """Container first (not public), publish once it is FINISHED. None while Instagram processes."""
        staged = row['staged_id']
        if not staged:
            staged = await self.meta.stage_instagram(tenant, row['location'], row['text'], row['media_url'], row['media_type'], conn=conn)
            await conn.execute('UPDATE tank.trigger_posts SET staged_id=$3,staged_checks=0 WHERE tenant_id=$1 AND id=$2', tenant, row['id'], staged)
        status = await self.meta.instagram_status(tenant, staged, conn=conn)
        if status == 'FINISHED':
            return await self.meta.publish_instagram(tenant, row['location'], staged, conn=conn)
        if status == 'PUBLISHED':
            raise GoogleFailure(502, uncertain=True)  # Published by an earlier attempt: retry finds it.
        if status == 'IN_PROGRESS' and row['staged_checks'] < INSTAGRAM_CHECKS:
            return None
        await conn.execute('UPDATE tank.trigger_posts SET staged_id=NULL,staged_checks=0 WHERE tenant_id=$1 AND id=$2', tenant, row['id'])
        raise GoogleFailure(422, 'Instagram could not process the media' if status != 'IN_PROGRESS'
                            else 'Instagram did not finish processing the media in time')

    async def reply(self, tenant, args):
        async with self.pool.acquire() as conn, conn.transaction():
            connection = await conn.fetchrow('SELECT * FROM tank.trigger_gbp_connections WHERE tenant_id=$1 FOR UPDATE', tenant)
            row = await conn.fetchrow('SELECT * FROM tank.trigger_gbp_replies WHERE tenant_id=$1 AND id=$2 FOR UPDATE', tenant, args.reply_id)
            if (not row or row['revision'] != args.expected_revision or not connection or connection['status'] != 'connected'
                    or connection['generation'] != row['generation'] or connection['location'] != row['location']
                    or obj(row['report']).get('complete') is not True):
                raise HTTPException(409)
            digest = hashlib.sha256(row['text'].encode()).hexdigest()
            if digest == row['sent_hash']:
                return {'reply_id': str(row['id']), 'state': 'sent'}
            if row['state'] not in {'draft', 'failed'}:
                raise HTTPException(409)
            await conn.execute("UPDATE tank.trigger_gbp_replies SET state='sending' WHERE tenant_id=$1 AND id=$2", tenant, row['id'])
            try:
                # Google's updateReply is a PUT to this one review/reply resource:
                # editing replaces it, and an identical retry cannot create a second reply.
                await self.google.request(tenant, 'PUT', V4 + row['location'] + '/reviews/' + row['review_id'] + '/reply',
                                          conn=conn, json={'comment': row['text']})
                ledger = await receipt(tenant, 'trigger.gbp.reply.send', conn=conn, data={'text':row['text'],'state':'sent','review_id':row['review_id']})
                await conn.execute("""UPDATE tank.trigger_gbp_replies SET state='sent',sent_hash=$3,
                    platform_error=NULL,sent_at=COALESCE(sent_at,now()),ledger_id=$4 WHERE tenant_id=$1 AND id=$2""", tenant, row['id'], digest, ledger)
                return {'reply_id': str(row['id']), 'state': 'sent', 'ledger_id': str(ledger)}
            except GoogleFailure as error:
                await conn.execute("UPDATE tank.trigger_gbp_replies SET state='failed',platform_error=$3 WHERE tenant_id=$1 AND id=$2", tenant, row['id'], error.message)
                return {'reply_id': str(row['id']), 'state': 'failed', 'platform_error': error.message}


async def publish_due(runtime):
    from trigger_marketing import Marketing
    admin = runtime.admin_pool()
    with tenant_scope(None, administrative=True):
        tenants = await admin.fetch('''SELECT DISTINCT tenant_id FROM tank.trigger_posts p
            WHERE channel IN ('gbp','facebook','instagram','linkedin','x','tiktok','youtube') AND planned_at<=now()
                AND (staged_check_at IS NULL OR staged_check_at<=now()) AND (
                (delivery='inflight' AND lease_until<now()) OR
                (delivery='pending' AND attempts<3 AND (state='scheduled' OR
                    (state='failed' AND retryable AND retry_at<=now()))
                AND (channel='gbp' OR EXISTS(SELECT 1 FROM tank.trigger_meta_connections m
                    WHERE channel='facebook' AND m.tenant_id=p.tenant_id AND m.status='connected' AND m.sealed IS NOT NULL
                    AND m.page_id=p.location AND m.generation=p.connection_generation)
                OR EXISTS(SELECT 1 FROM tank.trigger_meta_connections m
                    WHERE channel='instagram' AND media_url IS NOT NULL AND m.tenant_id=p.tenant_id AND m.status='connected'
                    AND m.sealed IS NOT NULL AND m.instagram_id=p.location AND m.generation=p.connection_generation)
                OR EXISTS(SELECT 1 FROM tank.trigger_social_connections s
                    WHERE s.tenant_id=p.tenant_id AND s.network=p.channel AND s.status='connected' AND s.sealed IS NOT NULL
                    AND s.account_id=p.location AND s.generation=p.connection_generation
                    AND (p.channel NOT IN ('tiktok','youtube') OR p.media_type='video')))))
            ORDER BY tenant_id LIMIT 100''')
    for row in tenants:
        try:
            with tenant_scope(row['tenant_id']):
                await Publisher(Marketing(runtime.pool())).once(row['tenant_id'])
        except Exception as error:  # noqa: BLE001 — isolate tenants without logging provider data
            logging.getLogger(__name__).warning('Trigger publication unavailable (%s)', type(error).__name__)


async def publish_loop(runtime):
    while True:
        try:
            await publish_due(runtime)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — never log Google bodies, credentials or prompts
            logging.getLogger(__name__).warning('Trigger publication unavailable')
        await asyncio.sleep(15)
