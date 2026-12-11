# Staging Auto-Publish Addendum — 2026-12-11

## End-to-end result
- GitHub Actions run: `48680344130` — completed successfully.
- Story: `คดีเพชรซาอุฯ: เรื่องจริงกับข่าวลือบลูไดมอนด์`.
- Project: `2b21b354-7d6d-4d2a-b0be-c36051f1dd07`.
- Job: `515248f7-1159-44be-9116-a3848c0c9214`.
- TTS job: `0c004306-f33b-477b-b4d5-627f503035e0`.
- Slot: `1124788` — published.
- YouTube video ID: `aH6eUOV7Zoo`.
- URL: https://www.youtube.com/watch?v=aH6eUOV7Zoo
- YouTube publish endpoint returned `ok=true`, `verified=true`, and `privacyStatus=public`.
- R2 quota after publish: `used_today=2`, `reserved=0`, limit 6/day. The count includes the first public upload, which could not be privatized with the current OAuth permission.

## Content correction
- The first upload (`nxDSZD-6Uiw`) presented the existence of the 50-carat Blue Diamond too definitively.
- The corrected replacement explicitly distinguishes reported claims from the dispute: some reports describe a missing blue diamond, while a former Thai investigator's interview states that it did not appear in the Saudi asset inventory. The script labels the diamond's existence as disputed, not confirmed.
- Corrected video description includes source references: The National (2016), Al Jazeera (2022), and GMM25 interview with a former investigator (2023).
- Added a Saudi-case content gate requiring the key facts and the disputed-existence framing. Unsupported return-year claims are rejected.

## OAuth limitation — unresolved
- Attempted to set the first upload to private through YouTube Data API `videos.update`.
- Google returned HTTP 403: insufficient authentication scopes.
- The currently connected YouTube OAuth grant can upload, but it does not authorize updating the privacy/status of an existing video.
- The first upload `nxDSZD-6Uiw` therefore remains public. Its R2 history is marked `published_needs_correction`; it was not falsely recorded as private or deleted.
- To privatize it automatically, the channel must be reauthorized with a YouTube scope that permits video updates (for example `youtube.force-ssl`). No secret or API key was requested or exposed.

## Automation and reliability fixes
- Staging Worker `moneyloveme-staging` is on version 200, 100% traffic.
- Worker Cron retains only `17 3 * * *` for the existing intelligence task. The six-per-day publisher is scheduled by GitHub Actions at `0 */4 * * *`.
- One-time force/correction trigger files were removed from the main branch after the verification run.
- Staging storage Worker public workers.dev endpoint was enabled; the render workflow's OIDC-backed R2 upload succeeded.
- Render workflow now caches pip/Playwright dependencies and no longer installs unused Edge TTS/eSpeak packages.
- Staging API callbacks use curl/browser-compatible requests rather than Python's blocked default browser signature.
- TTS fallback remains Google Chirp → Gemini → VoxCPM2 Voice Design. Auto-publish does not use the user's cloned voice.
- Story-generation fallback is Groq → Gemini → Cloudflare Workers AI SEA-LION; auto-publish rejects offline generic templates.
- Added a compact 12-scene structured Thai narration generator and topic-specific quality checks.
- Added a final publish-state reconciliation step to avoid races between the Agent dispatch response and the YouTube publish callback. Job, slot, history, quota, and active-lock records are reconciled.

## Verified boundaries
- Only `moneyloveme-staging` was deployed.
- Production Worker `moneyloveme` was not modified.
- VoxCPM2 Worker `voxcpm-chat-tts` and the Hugging Face Space were not modified.
- Existing R2 voice assets and OAuth files were preserved.
- No R2 objects were deleted.

## Final follow-up — OAuth scope and pending correction
- Staging Worker version 201 is now active at 100% traffic (deployment `1028a323-9e42-478d-b683-94023314da9b`).
- The existing YouTube OAuth refresh token still lacks `youtube.force-ssl`; this was confirmed by reading only the stored scope field (no token value was exposed).
- Updated the Staging OAuth connect flow to request `youtube.force-ssl` on the next user-approved reauthorization. Existing OAuth credentials were preserved; no silent reauthorization was attempted.
- Added `youtube-pending-corrections.json` to the main repository. The GitHub scheduler retries the privacy correction before each scheduled publish. Once the owner reauthorizes the channel from Studio's YouTube/Intelligence connection control and grants the added scope, the next scheduler run can set `nxDSZD-6Uiw` to private and reconcile its history/quota automatically.
- Until that reauthorization occurs, `nxDSZD-6Uiw` remains public. The corrected replacement `aH6eUOV7Zoo` is public and verified.
- One-time force/correction trigger files were removed; only the persistent pending-correction manifest remains.

- Final Staging Worker version 202 is active at 100% traffic (deployment `58905aa7-9f9c-46dc-85cd-f6057a734a69`). The pending privacy correction route is idempotent: once the existing video is private and metadata matches, later four-hour runs skip another YouTube update call.
