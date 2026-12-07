# Money Love Me Studio Preview 1.5 — Cloud Repository

This repository contains the project source, the existing Cartoon Story Pack, the Google Cloud Text-to-Speech adapter, a Cloudflare scheduler Worker, and a GitHub Actions render workflow.

## First deployment

Cloudflare Workers Builds must use repository root `/`, no build command, and deploy command `npx wrangler deploy`. The root `wrangler.jsonc` deploys `cloudflare-agent/src/index.ts` as `money-love-me-agent`.

## Required configuration

### GitHub repository secret

- `GOOGLE_TTS_API_KEY`: Google Cloud Text-to-Speech API key (restrict it to Text-to-Speech API).
- `R2_WORKER_UPLOAD_TOKEN`: must equal the current `UPLOAD_TOKEN` secret on the `money-love-me-storage` Worker. Rotate it in Cloudflare if the previous value is unavailable, then update both locations.

### Cloudflare Worker secrets

For `money-love-me-agent`, set:

- `GITHUB_TOKEN`: fine-grained PAT for this repository with Contents: Read-only and Actions: Read and write.
- `GITHUB_OWNER`: `labpic-dev`
- `GITHUB_REPO`: `moneyloveme`
- `CONTROL_TOKEN`: a separate long random token for manual `/run` requests.

Worker variables:

- `GITHUB_WORKFLOW`: `cloud-render.yml`
- `GITHUB_REF`: `main`

The existing storage Worker remains separate: `money-love-me-storage` with R2 binding `MEDIA` pointing to `moneyloveme999`. Do not make the bucket public.

## Render workflow

- Manual: GitHub Actions → Money Love Me Studio Cloud Render → Run workflow.
- Daily: the Cloudflare scheduler triggers the workflow at 18:00 Asia/Bangkok (11:00 UTC).
- Queue: add a reviewed Story JSON as `queue/daily.json` to enable daily rendering. Without that file, the scheduler skips the run to avoid repeating sample content.
- Rendered MP4 is saved as a GitHub Actions artifact; when `R2_WORKER_UPLOAD_TOKEN` is configured, it is also uploaded to the private R2 bucket.

## Current limits

This workflow renders a supplied Story JSON; it does not generate a unique new story by itself and does not auto-publish to YouTube. YouTube OAuth and a story-generation source must be configured separately before fully hands-off daily publishing.
