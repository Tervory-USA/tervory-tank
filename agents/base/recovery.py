"""Deterministic batch control; missing evidence remains unknown."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import hashlib
import ipaddress
import json
import re
import unicodedata
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException

MAX_RECOVERY = 10
LOOKUPS_PER_TURN = 4


def public_domain(value: str) -> str:
    parsed = urlsplit(value if "://" in value else f"https://{value}")
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
        raise ValueError("a public business domain is required")
    if parsed.query or parsed.fragment or parsed.port not in (None, 80, 443):
        raise ValueError("URL credentials, queries and fragments are not accepted")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("IP addresses are not business domains")
    if (
        not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
        or host.endswith((".local", ".internal", ".localhost", ".test", ".invalid"))
    ):
        raise ValueError("a public business domain is required")
    return host


def lookup_body(*, name: str = "", domain: str = "", url: str = "") -> dict[str, str]:
    if domain or url:
        return {"type": "by_domain", "domain": public_domain(domain or url)}
    name = name.strip()
    if not 3 <= len(name) <= 30 or not re.fullmatch(r"[\w &'’().,-]+", name):
        raise ValueError("a public business name of 3–30 characters is required")
    return {"type": "by_name", "name": name}


def name_key(value):
    return ' '.join(re.findall(r'\w+', unicodedata.normalize('NFKC', str(value)).casefold()))


def public_site(value):
    try:
        try:
            from reference_security import public_url
        except ModuleNotFoundError:
            try:
                from agents._brain.security import public_url
            except ModuleNotFoundError:  # Tank copies modules from tank/ only.
                from access import origin
                def public_url(value):
                    return origin(value, https=False)
        if not isinstance(value, str) or len(value) > 160:
            return None
        parsed = urlsplit(value)
        if parsed.query or parsed.fragment:
            return None
        public_url(value)
        return value.rstrip('/')
    except (ValueError, TypeError, HTTPException):
        return None


def object_value(value):
    try:
        value = json.loads(value) if isinstance(value, str) else value
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def code_plan(body):
    available = {tool['function']['name']: tool['function'] for tool in body.tools or []}
    forced = (body.tool_choice.get('function') or {}).get('name') if isinstance(body.tool_choice, dict) else None
    calls = {}
    answers = []
    for index, message in enumerate(body.messages):
        if message['role'] == 'assistant':
            for call in message.get('tool_calls') or []:
                if not isinstance(call, dict) or not call.get('id') or call['id'] in calls:
                    return None
                function = call.get('function') or {}
                calls[call['id']] = (function.get('name'), object_value(function.get('arguments')))
        elif message['role'] == 'tool' and message.get('tool_call_id') in calls:
            name, args = calls[message['tool_call_id']]
            answers.append((index, name, args, object_value(message.get('content'))))

    def tool(name, args):
        if name not in available or body.tool_choice == 'none' or forced and forced != name:
            return None
        encoded = json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        identity = hashlib.sha256(json.dumps([len(body.messages), name, args], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
        return {'id': 'call_' + identity, 'type': 'function', 'function': {'name': name, 'arguments': encoded}}

    def action(items):
        return {'role': 'assistant', 'content': None, 'tool_calls': items}

    def finish(result):
        if body.tool_choice == 'required' or forced:
            return None
        # Existing pipeline wording is authoritative. Do not turn an unresolved
        # row, failed probe or sandbox self-check into a sourced success claim.
        summary = result.get('summary')
        return {'role': 'assistant', 'content': summary if isinstance(summary, str) and summary else 'Base pipeline finished.'}

    first = not calls and not answers
    instructed = any(message['role'] == 'user' and isinstance(message.get('content'), str)
                     and 'first plan briefly and call pipeline_run' in message['content'].lower() for message in body.messages)
    if first and (instructed or forced == 'pipeline_run'):
        function = available.get('pipeline_run') or {}
        if function and not function.get('parameters', {}).get('required'):
            initial = tool('pipeline_run', {})
            if initial:
                return action([initial])

    states = [entry for entry in answers if entry[1] in ('pipeline_run', 'retry_record') and 'pipeline_status' in entry[3]]
    if not states:
        if any(name == 'pipeline_run' for _, name, _, _ in answers):
            return finish({'summary': 'Base could not complete this request.'})
        return None
    index, _, _, result = states[-1]
    # A fresh human turn can change the goal. Tool and memory text cannot.
    if any(message['role'] == 'user' for message in body.messages[index + 1:]):
        return None
    if result.get('pipeline_status') != 'done':
        return finish({**result, 'summary': result.get('summary') or 'Base could not complete this request.'})
    unresolved = result.get('unresolved')
    if not isinstance(unresolved, list) or len(unresolved) > 20:
        return None
    if not unresolved:
        return finish(result)
    records = {}
    for row in unresolved[:MAX_RECOVERY]:
        if not isinstance(row, dict):
            return None
        try:
            identity = str(UUID(str(row['id'])))
        except (ValueError, KeyError, TypeError):
            return None
        records[identity] = row

    attempted, retried, candidates = set(), set(), {}
    skills = result.get('skills') or {}
    ref = skills.get('base.find_site', '') if isinstance(skills, dict) else ''
    version = ref.partition('@')[2] if isinstance(ref, str) and ref.startswith('base.find_site@') else ''
    version = version if re.fullmatch(r'\d+\.\d+\.\d+', version) else ''
    for name, args in calls.values():
        if name == 'retry_record':
            retried.add(args.get('record_id'))
        if name == 'skala_run' and args.get('skill_id') == 'base.find_site' and args.get('version') == version:
            payload = object_value(args.get('input'))
            attempted.add((payload.get('_base_record_id'), name_key(payload.get('name', ''))))
    for _, name, args, output in answers:
        if name == 'retry_record':
            retried.add(args.get('record_id'))
        if name != 'skala_run' or args.get('skill_id') != 'base.find_site' or args.get('version') != version:
            continue
        payload = object_value(args.get('input'))
        identity = payload.get('_base_record_id')
        attempted.add((identity, name_key(payload.get('name', ''))))
        site = output.get('website') or {}
        if not isinstance(site, dict) or output.get('blocked_by_check') or output.get('challenge'):
            continue
        address = public_site(site.get('value'))
        try:
            confidence = Decimal(str(site.get('confidence')))
        except InvalidOperation:
            continue
        source = str(site.get('source') or '')
        evidence = output.get('evidence')
        if (identity in records and address and confidence.is_finite() and 70 <= confidence <= 100
                and source.startswith(('search:searxng', 'guess:domain'))
                and evidence in ('phone', 'zip', 'street', 'first_party:phone', 'first_party:address')):
            candidates[identity] = address

    # Retry serially: the room's existing single-flight gate owns the mutation.
    for identity, address in candidates.items():
        if identity not in retried and address != records[identity].get('website'):
            retry = tool('retry_record', {'record_id': identity, 'website': address})
            if retry:
                return action([retry])
    lookups = []
    if version and 'skala_run' in available:
        for identity, row in records.items():
            if row.get('needs_person') or row.get('status') != 'done':
                continue
            lookup = object_value(row.get('lookup'))
            aliases = row.get('aliases') or []
            if not isinstance(aliases, list):
                aliases = []
            # A completed pipeline has already searched the ordinary name. Only
            # an explicit missing pass or a distinct supplied alias merits work.
            names = ([] if row.get('site_search_complete', True) else [row.get('name')]) + aliases[:2]
            for name in names:
                if not isinstance(name, str) or not 2 <= len(name) <= 120:
                    continue
                key = (identity, name_key(name))
                if key in attempted or (row.get('site_search_complete', True) and key[1] == name_key(row.get('name', ''))):
                    continue
                payload = {field: str(lookup[field])[:160] for field in ('city', 'state', 'phone', 'zip', 'address') if lookup.get(field)}
                payload.update(name=name, _base_record_id=identity)
                call = tool('skala_run', {'skill_id': 'base.find_site', 'version': version, 'input': payload})
                if call:
                    lookups.append(call)
                    attempted.add(key)
                if len(lookups) == LOOKUPS_PER_TURN:
                    return action(lookups)
    return action(lookups) if lookups else finish(result)


def cheapest_policy(policy, roster, fallbacks, tokens_in, tokens_out, excluded=()):
    """Choose only from this policy's existing approved model chain."""
    primary = policy.get('escalation_model') if str(policy.get('model', '')).startswith('skill:') else policy.get('model')
    allowed = {primary, *fallbacks}
    prices = []
    for row in roster:
        name = row.get('name')
        if not isinstance(name, str) or not name or name not in allowed or name in excluded:
            continue
        try:
            rates = [Decimal(str(row.get(field))) for field in ('input_usd_per_m', 'output_usd_per_m')]
            if not all(rate.is_finite() and rate >= 0 for rate in rates):
                continue
        except (InvalidOperation, ValueError, TypeError):
            continue
        prices.append((rates[0] * tokens_in + rates[1] * tokens_out, name))
    prices.sort()
    if not prices:
        return None
    return {**policy, 'model': prices[0][1], 'rung': 2, 'escalation_model': None,
            'fallbacks': [name for _, name in prices[1:]], 'candidate_model': None, 'shadow_rate': 0}
