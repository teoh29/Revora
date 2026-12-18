"""Object storage for asset versions (Section 3.4, upload consistency).

On AWS, files go to the versioned S3 bucket named in S3_BUCKET. Each PutObject
returns a new S3 VersionId, which is saved in ASSET_VERSIONS.s3_version_id.

On a laptop with S3_BUCKET left empty, LocalStorage imitates the same
behaviour with folders under local_uploads/, so the upload flow can be built
and tested without an AWS account. local_uploads/ is git-ignored.
"""
import base64
import hashlib
import json
import os
import shutil
import uuid

from flask import current_app


class StorageError(Exception):
    """Raised when a file could not be stored; the version is marked FAILED."""


class S3Storage:
    is_local = False

    def __init__(self, bucket, region):
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            region_name=region,
            config=Config(signature_version="s3v4", retries={"max_attempts": 3, "mode": "standard"}),
        )

    def put(self, key, data, sha256_hex, content_type, metadata):
        """Single-part PutObject with a SHA-256 checksum. S3 rejects the
        request if the bytes it receives do not match the checksum."""
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            resp = self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentType=content_type or "application/octet-stream",
                ChecksumSHA256=base64.b64encode(bytes.fromhex(sha256_hex)).decode(),
                Metadata=metadata,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(str(exc)) from exc
        version_id = resp.get("VersionId")
        if not version_id or version_id == "null":
            raise StorageError("S3 returned no VersionId. Is bucket versioning enabled?")
        return version_id

    def copy_version(self, key, source_version_id, content_type, metadata):
        """Server-side copy of an older version onto the same key (restore).
        The bytes never pass through EC2; S3 creates a new VersionId and
        recomputes the SHA-256 checksum."""
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            resp = self.client.copy_object(
                Bucket=self.bucket,
                Key=key,
                CopySource={"Bucket": self.bucket, "Key": key, "VersionId": source_version_id},
                MetadataDirective="REPLACE",
                ContentType=content_type or "application/octet-stream",
                Metadata=metadata,
                ChecksumAlgorithm="SHA256",
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(str(exc)) from exc
        version_id = resp.get("VersionId")
        if not version_id or version_id == "null":
            raise StorageError("S3 returned no VersionId. Is bucket versioning enabled?")
        return version_id

    def list_versions(self, key):
        """Every stored version of one key, with the metadata written at upload.
        Used by reconciliation (ListObjectVersions + HeadObject)."""
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            pages = self.client.get_paginator("list_object_versions").paginate(Bucket=self.bucket, Prefix=key)
            for page in pages:
                for v in page.get("Versions", []):
                    if v["Key"] != key:
                        continue
                    head = self.client.head_object(Bucket=self.bucket, Key=key, VersionId=v["VersionId"],
                                                   ChecksumMode="ENABLED")
                    checksum = head.get("ChecksumSHA256")
                    yield {
                        "version_id": v["VersionId"],
                        "size": head["ContentLength"],
                        "metadata": head.get("Metadata", {}),
                        # S3's own SHA-256 of the stored bytes, as hex (None if not recorded)
                        "stored_sha256": base64.b64decode(checksum).hex() if checksum and "-" not in checksum else None,
                    }
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(str(exc)) from exc

    def download_url(self, key, version_id, filename, seconds, inline=False, content_type=None):
        """Presigned GET for one exact version, valid for `seconds` (300).
        inline=True lets the browser display it (preview) instead of saving it."""
        params = {
            "Bucket": self.bucket,
            "Key": key,
            "VersionId": version_id,
            "ResponseContentDisposition": f'{"inline" if inline else "attachment"}; filename="{filename}"',
        }
        if content_type:
            params["ResponseContentType"] = content_type
        return self.client.generate_presigned_url("get_object", Params=params, ExpiresIn=seconds)


class LocalStorage:
    is_local = True

    def __init__(self, root):
        self.root = root

    def _path(self, key, version_id):
        # Keys are built by the app from UUIDs only, never from user input.
        return os.path.join(self.root, *key.split("/"), version_id)

    def put(self, key, data, sha256_hex, content_type, metadata):
        version_id = uuid.uuid4().hex
        path = self._path(key, version_id)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
            self._write_meta(path, metadata)
        except OSError as exc:
            raise StorageError(str(exc)) from exc
        return version_id

    def copy_version(self, key, source_version_id, content_type, metadata):
        version_id = uuid.uuid4().hex
        path = self._path(key, version_id)
        try:
            shutil.copyfile(self._path(key, source_version_id), path)
            self._write_meta(path, metadata)
        except OSError as exc:
            raise StorageError(str(exc)) from exc
        return version_id

    @staticmethod
    def _write_meta(path, metadata):
        # Imitates S3 object metadata (x-amz-meta-*) in a small side file.
        with open(path + ".meta.json", "w", encoding="utf-8") as f:
            json.dump(metadata or {}, f)

    def list_versions(self, key):
        folder = os.path.join(self.root, *key.split("/"))
        if not os.path.isdir(folder):
            return
        for name in os.listdir(folder):
            if name.endswith(".meta.json"):
                continue
            path = os.path.join(folder, name)
            try:
                with open(path + ".meta.json", encoding="utf-8") as f:
                    metadata = json.load(f)
            except (OSError, ValueError):
                metadata = {}  # files uploaded before metadata was recorded
            with open(path, "rb") as f:
                stored_sha256 = hashlib.sha256(f.read()).hexdigest()
            yield {"version_id": name, "size": os.path.getsize(path),
                   "metadata": metadata, "stored_sha256": stored_sha256}

    def file_path(self, key, version_id):
        return self._path(key, version_id)


def get_storage():
    """One storage object per app: S3 when S3_BUCKET is set, otherwise local."""
    app = current_app
    if "revora_storage" not in app.extensions:
        bucket = app.config.get("S3_BUCKET")
        if bucket:
            app.extensions["revora_storage"] = S3Storage(bucket, app.config["AWS_REGION"])
        else:
            app.extensions["revora_storage"] = LocalStorage(app.config["LOCAL_UPLOAD_DIR"])
    return app.extensions["revora_storage"]
