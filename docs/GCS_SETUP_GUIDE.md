# GCS Setup Guide

## Manual actions

1. Create a private GCS bucket.
2. Enable uniform bucket-level access.
3. Enable public-access prevention.
4. Configure least-privilege IAM for the runtime service account.
5. Configure ADC/workload identity for the runtime.
6. Configure object versioning or retention only after review.

No bucket or Google Cloud resource was created by this repository workflow.

## Application behavior

Production requires `STORAGE_BACKEND=gcs` and `GCS_BUCKET_NAME`.
Objects use user/category-scoped keys and are not made public.
Local storage is not permitted as an automatic production fallback.

Real GCS operations remain unverified until synthetic testing against an
authorized disposable bucket.
