#!/bin/sh
# Buckets, and what the backend and worker may do after logging in with their certificates.
# MinIO picks the policy named like the certificate's common name. Idempotent.
set -eu
mc alias set local https://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"
mc mb --ignore-existing "local/$MINIO_BUCKET" "local/$MINIO_BUCKET-test"  # -test: the test suite
for name in backend worker; do
    mc admin policy create local "$name" /dev/stdin <<POLICY
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
      "Resource": ["arn:aws:s3:::$MINIO_BUCKET", "arn:aws:s3:::$MINIO_BUCKET-test"]
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"],
      "Resource": ["arn:aws:s3:::$MINIO_BUCKET/*", "arn:aws:s3:::$MINIO_BUCKET-test/*"]
    }
  ]
}
POLICY
done
echo "MinIO buckets and policies ready."
