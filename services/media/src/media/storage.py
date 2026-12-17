"""Cloudflare R2 helpers (S3-compatible API). Key layout matches packages/db/src/storage-keys.ts."""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import boto3
from botocore.config import Config

from .config import Settings, get_settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


def _safe(name: str) -> str:
    name = unicodedata.normalize("NFKD", name)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")[:120]
    return name or "file"


class R2Key:
    @staticmethod
    def source(org_id: str, source_video_id: str, filename: str) -> str:
        return f"orgs/{org_id}/source/{source_video_id}/{_safe(filename)}"

    @staticmethod
    def normalized(org_id: str, source_video_id: str) -> str:
        return f"orgs/{org_id}/source/{source_video_id}/normalized.mp4"

    @staticmethod
    def thumbnail(org_id: str, source_video_id: str, index: int) -> str:
        return f"orgs/{org_id}/source/{source_video_id}/thumb-{index}.jpg"

    @staticmethod
    def submission(org_id: str, submission_id: str, filename: str) -> str:
        return f"orgs/{org_id}/submissions/{submission_id}/{_safe(filename)}"

    @staticmethod
    def render(org_id: str, brief_id: str, filename: str) -> str:
        return f"orgs/{org_id}/renders/{brief_id}/{_safe(filename)}"

    @staticmethod
    def model(model_name: str, version: str) -> str:
        return f"models/{_safe(model_name)}/{_safe(version)}/model.bin"


@lru_cache
def _client(endpoint: str | None, key_id: str | None, secret: str | None) -> S3Client:
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=key_id,
        aws_secret_access_key=secret,
        region_name="auto",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def client(settings: Settings | None = None) -> S3Client:
    s = settings or get_settings()
    secret = s.r2_secret_access_key.get_secret_value() if s.r2_secret_access_key else None
    return _client(s.s3_endpoint, s.r2_access_key_id, secret)


def presign_get(key: str, expires_s: int = 3600, settings: Settings | None = None) -> str:
    s = settings or get_settings()
    return client(s).generate_presigned_url(
        "get_object", Params={"Bucket": s.r2_bucket, "Key": key}, ExpiresIn=expires_s
    )


def presign_put(key: str, content_type: str, expires_s: int = 900, settings: Settings | None = None) -> str:
    s = settings or get_settings()
    return client(s).generate_presigned_url(
        "put_object",
        Params={"Bucket": s.r2_bucket, "Key": key, "ContentType": content_type},
        ExpiresIn=expires_s,
    )


def download(key: str, path: str, settings: Settings | None = None) -> None:
    s = settings or get_settings()
    client(s).download_file(s.r2_bucket, key, path)


def upload(path: str, key: str, content_type: str, settings: Settings | None = None) -> None:
    s = settings or get_settings()
    extra: dict[str, Any] = {"ContentType": content_type}
    client(s).upload_file(path, s.r2_bucket, key, ExtraArgs=extra)
