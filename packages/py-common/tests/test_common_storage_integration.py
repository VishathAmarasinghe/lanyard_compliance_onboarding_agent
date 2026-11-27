"""Object storage against a real SeaweedFS (needs Docker)."""

from __future__ import annotations

import asyncio
import hashlib
import urllib.request
import uuid

import pytest
from platform_testkit import S3Server
from py_common.storage import Buckets, ObjectNotFoundError, ObjectStore

pytestmark = pytest.mark.integration


def _store(server: S3Server) -> ObjectStore:
    suffix = uuid.uuid4().hex[:8]
    return ObjectStore(
        endpoint=server.endpoint,
        region="us-east-1",
        access_key="test-access-key",
        secret_key="test-secret-key",  # noqa: S106 - anonymous test server
        buckets=Buckets(quarantine=f"quarantine-{suffix}", clean=f"clean-{suffix}"),
    )


def test_put_get_head_list_and_delete(s3_server: S3Server) -> None:
    async def scenario() -> None:
        store = _store(s3_server)
        bucket = store.buckets.quarantine
        await store.create_bucket(bucket)
        await store.create_bucket(bucket)  # idempotent
        data = b"%PDF-1.7 SPECIMEN - SYNTHETIC"
        digest = hashlib.sha256(data).hexdigest()
        key = f"quarantine/talentbridge/{uuid.uuid4()}/{digest}"
        etag = await store.put(
            bucket, key, data, content_type="application/pdf", metadata={"sha256": digest}
        )
        assert etag
        assert await store.get(bucket, key) == data
        head = await store.head(bucket, key)
        assert head is not None
        assert head.size == len(data)
        assert head.content_type == "application/pdf"
        assert head.metadata == {"sha256": digest}
        assert await store.exists(bucket, key)

        other = key.rsplit("/", 1)[0] + "/verdicts/one.json"
        await store.put(bucket, other, b"{}", content_type="application/json")
        prefix = key.rsplit("/", 1)[0] + "/"
        assert await store.list_keys(bucket, prefix) == sorted([key, other])

        await store.delete(bucket, key)
        await store.delete(bucket, key)  # deleting twice is fine
        assert not await store.exists(bucket, key)
        assert await store.head(bucket, key) is None
        with pytest.raises(ObjectNotFoundError):
            await store.get(bucket, key)

    asyncio.run(scenario())


def test_a_presigned_url_downloads_the_object(s3_server: S3Server) -> None:
    async def scenario() -> str:
        store = _store(s3_server)
        await store.create_bucket(store.buckets.clean)
        await store.put(store.buckets.clean, "doc.pdf", b"hello", content_type="application/pdf")
        with pytest.raises(ValueError, match="within an hour"):
            await store.presigned_get_url(store.buckets.clean, "doc.pdf", expires_in=86400)
        return await store.presigned_get_url(store.buckets.clean, "doc.pdf", expires_in=60)

    url = asyncio.run(scenario())
    assert "X-Amz-Signature" in url
    with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310 - local test server
        assert response.read() == b"hello"


def test_listing_pages_through_many_keys(s3_server: S3Server) -> None:
    async def scenario() -> None:
        store = _store(s3_server)
        bucket = store.buckets.clean
        await store.create_bucket(bucket)
        keys = [f"many/{index:04d}" for index in range(1005)]
        await asyncio.gather(*(store.put(bucket, key, b"x") for key in keys))
        assert await store.list_keys(bucket, "many/") == keys

    asyncio.run(scenario())
