"""A post's video, fetched once from the client's public https address for Tank to upload.

TikTok (FILE_UPLOAD) and YouTube (resumable upload) take the bytes from Tank, so the
address never has to be verified with either network. The fetch is the shared pinned
public request (access.public_stream): every DNS answer must be a public address, no
redirects, default port only. The file lives in a private temporary file for the one
upload and is deleted afterwards; nothing is kept.
"""
from __future__ import annotations

import asyncio
import os
import tempfile
from contextlib import asynccontextmanager

import httpx
from access import public_stream
from trigger_google import GoogleFailure

LIMIT = 1 << 30  # 1 GiB: well inside TikTok's 4 GB and YouTube's 256 GiB.
SECONDS = 600
TYPES = {'video/mp4', 'video/quicktime', 'video/webm'}


class Video:
    def __init__(self, handle, size, content_type):
        self.handle, self.size, self.content_type = handle, size, content_type

    def read(self, start, end):
        """Bytes start..end inclusive."""
        self.handle.seek(start)
        return self.handle.read(end - start + 1)


@asynccontextmanager
async def video(url):
    with tempfile.TemporaryFile(prefix='trigger-media-') as handle:
        size, content_type = 0, None
        try:
            async with asyncio.timeout(SECONDS), public_stream(url) as response:
                if response.status_code != 200:
                    raise GoogleFailure(422, 'The video address answered ' + str(response.status_code) + '.')
                content_type = response.headers.get('content-type', '').split(';')[0].strip().lower()
                if content_type not in TYPES:
                    raise GoogleFailure(422, 'The video must be an MP4, MOV or WebM file.')
                declared = response.headers.get('content-length')
                if declared and declared.isdigit() and int(declared) > LIMIT:
                    raise GoogleFailure(422, 'The video is larger than 1 GB.')
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > LIMIT:
                        raise GoogleFailure(422, 'The video is larger than 1 GB.')
                    await asyncio.to_thread(handle.write, chunk)
        except (TimeoutError, httpx.HTTPError):
            raise GoogleFailure(503, None) from None  # Retried with back-off.
        except ValueError:
            raise GoogleFailure(422, 'The video address must be a public https address with no redirect.') from None
        except OSError:
            raise GoogleFailure(503, None) from None
        if size == 0:
            raise GoogleFailure(422, 'The video file is empty.')
        handle.flush()
        os.fsync(handle.fileno())
        yield Video(handle, size, content_type)
