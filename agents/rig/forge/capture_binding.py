"""Pure-data capture binding shared by room, brain, Forge and GPU images.

This is not an issuer. Only the existing Tank reservation/paid-step controls can
supply an execution grant. Presence of this record never authorizes execution.
"""
import hashlib
import json
import re
from uuid import UUID


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def validate_capture(binding, inputs):
    if not isinstance(binding, dict) or set(binding) != {
        'format', 'capture_id', 'handoff_version', 'manifest_sha256', 'source_revision',
        'image', 'approval_id', 'photos', 'request_sha256',
    } or binding['format'] != 'rig-capture-forge/1':
        raise ValueError('Invalid capture binding')
    for key in ('capture_id', 'approval_id'):
        if not isinstance(binding[key], str) or str(UUID(binding[key])) != binding[key]:
            raise ValueError('Invalid capture identity')
    for key, minimum in (('handoff_version', 1), ('source_revision', 64)):
        if type(binding[key]) is not int or binding[key] < minimum:
            raise ValueError('Invalid capture revision')
    for key in ('manifest_sha256', 'request_sha256'):
        if not isinstance(binding[key], str) or not re.fullmatch('[a-f0-9]{64}', binding[key]):
            raise ValueError('Invalid capture digest')
    if not isinstance(binding['image'], str) or not re.fullmatch(r'[a-z0-9][a-z0-9./_-]+@sha256:[a-f0-9]{64}', binding['image']):
        raise ValueError('An immutable engine image is required')
    photos = binding['photos']
    if not isinstance(photos, list) or len(photos) != 64 or len(inputs) != 64 or len(set(inputs)) != 64:
        raise ValueError('Exactly 64 capture photos are required')
    for name, photo in zip(inputs, photos):
        if (not isinstance(photo, dict) or set(photo) != {'name', 'sha256', 'size_bytes'}
                or photo['name'] != name or not isinstance(name, str)
                or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,59}\.(?:png|jpg|jpeg)', name)
                or not isinstance(photo['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', photo['sha256'])
                or type(photo['size_bytes']) is not int or not 0 < photo['size_bytes'] <= 20_000_000):
            raise ValueError('Invalid capture photo binding')
    if sum(p['size_bytes'] for p in photos) > 1_000_000_000:
        raise ValueError('Capture exceeds the input limit')


def validate_request(body):
    binding = body.get('capture_binding')
    if binding is None:
        return
    validate_capture(binding, body['inputs'])
    if body['method'] != 'photogrammetry':
        raise ValueError('Capture requires the genuine photogrammetry path')
    # Explicit semantic fields, independent of model defaults and Decimal JSON.
    request = {key: body[key] for key in ('tenant_id', 'job_id', 'home_region', 'method', 'inputs',
        'dimensions_mm', 'max_triangles', 'max_bytes', 'timeout_seconds')}
    from decimal import Decimal
    request['cost_cap_usd'] = format(Decimal(str(body['cost_cap_usd'])).normalize(), 'f')
    request['unit_mm'] = float(body['unit_mm'])
    request['dimensions_mm'] = [float(n) for n in request['dimensions_mm']]
    if Decimal(request['cost_cap_usd']) <= 0 or digest(request) != binding['request_sha256']:
        raise ValueError('Capture execution request changed')


def verify_grant(binding, grant, scope, timeout):
    """Compare only an authenticated existing Tank response, never browser data."""
    if (not isinstance(grant, dict) or grant.get('tenant_id') != scope['tenant_id']
            or grant.get('job_id') != scope['job_id'] or grant.get('method') != 'photogrammetry'
            or grant.get('image') != binding['image'] or grant.get('timeout_seconds') != timeout
            or grant.get('paid_step_approval_id') != binding['approval_id']):
        raise ValueError('Tank admission does not match this capture')
