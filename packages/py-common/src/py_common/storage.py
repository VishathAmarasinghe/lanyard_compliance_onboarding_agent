"""Object storage on SeaweedFS through the S3 API (architecture section 16).

Each service uses its own S3 identity, scoped to the buckets it may touch
(deploy/compose/seaweedfs/start.sh). The calls are async: boto3 runs in worker threads, so a
large file never blocks the event loop. Swapping SeaweedFS for any S3 store is a config change.

    store = ObjectStore.from_settings("SCAN")
    await store.put(store.buckets.clean, key, data, content_type="application/pdf")
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from py_common.settings import S3Settings, s3_credentials

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

_NOT_FOUND = {"404", "NoSuchKey", "NotFound"}


class ObjectNotFoundError(KeyError):
    """The object does not exist (or this identity may not see it)."""


@dataclass(frozen=True)
class Buckets:
    quarantine: str
    clean: str


@dataclass(frozen=True)
class StoredObject:
    key: str
    size: int
    etag: str
    content_type: str | None
    metadata: Mapping[str, str]


def _is_not_found(error: ClientError) -> bool:
    return str(error.response.get("Error", {}).get("Code")) in _NOT_FOUND


class ObjectStore:
    """Put, get, list, delete and sign objects; every call is async."""

    def __init__(
        self,
        *,
        endpoint: str,
        region: str,
        access_key: str,
        secret_key: str,
        buckets: Buckets | None = None,
    ) -> None:
        self.buckets = buckets or Buckets(quarantine="quarantine", clean="clean")
        self._client: S3Client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name=region,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=5,
                read_timeout=60,
            ),
        )

    @classmethod
    def from_settings(cls, role: str, settings: S3Settings | None = None) -> ObjectStore:
        """A store for a service identity (`API`, `SCAN`, `WORKFLOW`, `INGESTION`)."""
        settings = settings or S3Settings()
        credentials = s3_credentials(role)
        return cls(
            endpoint=settings.endpoint,
            region=settings.region,
            access_key=credentials.access_key.get_secret_value(),
            secret_key=credentials.secret_key.get_secret_value(),
            buckets=Buckets(settings.bucket_quarantine, settings.bucket_clean),
        )

    async def _run(self, method: Any, **kwargs: Any) -> Any:
        return await asyncio.to_thread(method, **kwargs)

    async def put(
        self,
        bucket: str,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, str] | None = None,
    ) -> str:
        """Store bytes; returns the ETag. Overwrites an existing object with the same key."""
        response = await self._run(
            self._client.put_object,
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            Metadata=dict(metadata or {}),
        )
        return str(response["ETag"]).strip('"')

    async def get(self, bucket: str, key: str) -> bytes:
        """The object's bytes; raises `ObjectNotFoundError` if it does not exist."""
        try:
            response = await self._run(self._client.get_object, Bucket=bucket, Key=key)
        except ClientError as error:
            if _is_not_found(error):
                raise ObjectNotFoundError(f"{bucket}/{key}") from None
            raise
        body = response["Body"]
        try:
            return bytes(await asyncio.to_thread(body.read))
        finally:
            body.close()

    async def head(self, bucket: str, key: str) -> StoredObject | None:
        """The object's size, ETag, type and metadata, or None if it does not exist."""
        try:
            response = await self._run(self._client.head_object, Bucket=bucket, Key=key)
        except ClientError as error:
            if _is_not_found(error):
                return None
            raise
        return StoredObject(
            key=key,
            size=int(response["ContentLength"]),
            etag=str(response["ETag"]).strip('"'),
            content_type=response.get("ContentType"),
            metadata=dict(response.get("Metadata", {})),
        )

    async def exists(self, bucket: str, key: str) -> bool:
        return await self.head(bucket, key) is not None

    async def delete(self, bucket: str, key: str) -> None:
        """Delete an object; deleting one that does not exist is not an error."""
        await self._run(self._client.delete_object, Bucket=bucket, Key=key)

    async def list_keys(self, bucket: str, prefix: str = "") -> list[str]:
        """Every key under a prefix, across pages, in key order."""
        keys: list[str] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
            if token:
                kwargs["ContinuationToken"] = token
            response = await self._run(self._client.list_objects_v2, **kwargs)
            keys.extend(str(item["Key"]) for item in response.get("Contents", []))
            if not response.get("IsTruncated"):
                return sorted(keys)
            token = response.get("NextContinuationToken")

    async def presigned_get_url(self, bucket: str, key: str, *, expires_in: int = 300) -> str:
        """A short-lived download link (minutes, architecture section 20)."""
        if not 1 <= expires_in <= 3600:
            raise ValueError("signed URLs expire within an hour")
        url = await self._run(
            self._client.generate_presigned_url,
            ClientMethod="get_object",
            Params={"Bucket": bucket, "Key": key},
            ExpiresIn=expires_in,
        )
        return str(url)

    async def create_bucket(self, bucket: str) -> None:
        """Create a bucket if it is missing (local set-up and tests; the stack has a job)."""
        try:
            await self._run(self._client.create_bucket, Bucket=bucket)
        except ClientError as error:
            code = str(error.response.get("Error", {}).get("Code"))
            if code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                raise
