#!/bin/sh
# Writes the S3 identities from the environment, then starts SeaweedFS (master, volume, filer, S3).
# One identity per service, scoped to the buckets it may touch (architecture sections 7 and 16):
#   api        writes quarantine; reads clean (to sign short-lived download URLs, SPEC-17)
#   scan       reads, lists and writes quarantine (verdict files, SPEC-07); writes clean
#   workflow   reads and lists clean
#   ingestion  reads clean
#   admin      bucket set-up and tests only
set -eu

Q="${S3_BUCKET_QUARANTINE:-quarantine}"
C="${S3_BUCKET_CLEAN:-clean}"

cat > /tmp/s3.json <<EOF
{
  "identities": [
    {"name": "admin",
     "credentials": [{"accessKey": "${S3_ADMIN_ACCESS_KEY}", "secretKey": "${S3_ADMIN_SECRET_KEY}"}],
     "actions": ["Admin", "Read", "List", "Tagging", "Write"]},
    {"name": "api",
     "credentials": [{"accessKey": "${S3_API_ACCESS_KEY}", "secretKey": "${S3_API_SECRET_KEY}"}],
     "actions": ["Write:${Q}", "Read:${C}"]},
    {"name": "scan",
     "credentials": [{"accessKey": "${S3_SCAN_ACCESS_KEY}", "secretKey": "${S3_SCAN_SECRET_KEY}"}],
     "actions": ["Read:${Q}", "List:${Q}", "Write:${Q}", "Write:${C}"]},
    {"name": "workflow",
     "credentials": [{"accessKey": "${S3_WORKFLOW_ACCESS_KEY}", "secretKey": "${S3_WORKFLOW_SECRET_KEY}"}],
     "actions": ["Read:${C}", "List:${C}"]},
    {"name": "ingestion",
     "credentials": [{"accessKey": "${S3_INGESTION_ACCESS_KEY}", "secretKey": "${S3_INGESTION_SECRET_KEY}"}],
     "actions": ["Read:${C}"]}
  ]
}
EOF
chmod 0644 /tmp/s3.json

exec /entrypoint.sh server \
  -dir=/data \
  -ip=seaweedfs \
  -ip.bind=0.0.0.0 \
  -s3 \
  -s3.port=8333 \
  -s3.config=/tmp/s3.json
