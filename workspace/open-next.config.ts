import { defineCloudflareConfig } from "@opennextjs/cloudflare";

// Private application responses use WORKSPACE_STATE, never a shared ISR cache.
export default defineCloudflareConfig();
