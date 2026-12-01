// Template: scripts/run.py fills in the placeholders for your own site (see README).
export const CONFIG = Object.freeze({
  "protocol": "boban-open-connect/1",
  "extension_id": "your-extension-id",
  "extension_version": "1.0.0",
  "capture_url": "https://creator.douyin.com/",
  "scope_version": "creator-session-identity-v2",
  "consent_version": "open-connect-data-and-live-v1",
  "cookie_policy": "url_matching_set_v1",
  "ingest_url": "https://your-domain.example/extension/v1/douyin/ingest"
});
export const WEB_ORIGINS = Object.freeze(["https://your-domain.example"]);
export const CREATOR_ORIGIN = "https://creator.douyin.com";
export const LIMITS = Object.freeze({message:8192, preview:2048, cookies:64, cookieBytes:16384, cookieItemBytes:4096, attemptMs:600000, previewMs:60000, armedMs:60000, networkMs:15000, flows:8});
