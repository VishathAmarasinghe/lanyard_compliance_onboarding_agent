#!/bin/sh
# One-shot job: create the quarantine and clean buckets with the admin identity.
# Idempotent: an existing bucket answers 409 BucketAlreadyOwnedByYou, which counts as done.
set -eu

ENDPOINT="http://seaweedfs:8333"
REGION="${S3_REGION:-us-east-1}"

for bucket in "${S3_BUCKET_QUARANTINE:-quarantine}" "${S3_BUCKET_CLEAN:-clean}"; do
  status=$(curl -sS -o /dev/null -w '%{http_code}' -X PUT \
    --aws-sigv4 "aws:amz:${REGION}:s3" \
    --user "${S3_ADMIN_ACCESS_KEY}:${S3_ADMIN_SECRET_KEY}" \
    "${ENDPOINT}/${bucket}")
  case "$status" in
    200|409) echo "create-buckets: ${bucket} ready (HTTP ${status})" ;;
    *) echo "create-buckets: ${bucket} failed (HTTP ${status})" >&2; exit 1 ;;
  esac
done
