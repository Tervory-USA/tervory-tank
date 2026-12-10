"use client";

// PostHog product analytics, session replay, error tracking and feature flags
// for the test phase. Off unless the Worker has POSTHOG_PROJECT_API_KEY.
//
// Privacy: every input is masked in replays; legal (Zenas) and security
// (Autumbra) pages, sign-in and device approval are never recorded and send
// no clicks, only a page view with the path. URLs lose their query and hash.
// People are identified only by an opaque hash of their Trigger sign-in id.
import { usePathname } from "next/navigation";
import { useEffect } from "react";
import { useSignin } from "./trigger-signin-provider";

type PostHog = typeof import("posthog-js/dist/module.no-external").default;

// Pages whose content is regulated or a credential: no replay, no autocapture.
export const PRIVATE_PATHS = ["/matters", "/moot", "/zenas", "/autumbra", "/sign-in", "/sign-up", "/oauth", "/cli/device", "/mobile"];

export function isPrivatePath(path: string): boolean {
  return PRIVATE_PATHS.some(prefix => path === prefix || path.startsWith(prefix + "/"));
}

export function cleanUrl(value: unknown): unknown {
  if (typeof value !== "string") return value;
  try {
    const url = new URL(value);
    return url.origin + url.pathname;
  } catch {
    return value.split(/[?#]/)[0];
  }
}

const URL_PROPERTIES = ["$current_url", "$referrer", "$initial_referrer", "$initial_current_url", "$prev_pageview_pathname"];

async function opaque(value: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`tervory:${value}`));
  return "ws_" + Array.from(new Uint8Array(digest).slice(0, 16), b => b.toString(16).padStart(2, "0")).join("");
}

let client: Promise<PostHog> | null = null;

function load(key: string, host: string): Promise<PostHog> {
  // The no-external build plus only the replay and error extensions (no surveys or toolbar).
  client ??= Promise.all([
    import("posthog-js/dist/module.no-external"),
    import("posthog-js/dist/posthog-recorder"),
    import("posthog-js/dist/exception-autocapture"),
  ]).then(([{ default: posthog }]) => {
    posthog.init(key, {
      api_host: host,
      defaults: "2026-08-30",
      person_profiles: "identified_only",
      capture_exceptions: true,
      disable_external_dependency_loading: true,
      disable_surveys: true,
      mask_all_element_attributes: true,
      autocapture: { element_attribute_ignorelist: ["value", "data-value", "aria-valuenow", "title"] },
      session_recording: { maskAllInputs: true, maskTextSelector: "[data-private], .private" },
      disable_session_recording: isPrivatePath(window.location.pathname),
      before_send: event => {
        if (!event) return event;
        const props = event.properties ?? {};
        for (const name of URL_PROPERTIES) if (name in props) props[name] = cleanUrl(props[name]);
        if (isPrivatePath(window.location.pathname) && event.event === "$autocapture") return null;
        return event;
      },
    });
    return posthog;
  });
  return client;
}

export function WorkspaceAnalytics({ apiKey, host }: { apiKey?: string; host?: string }) {
  const path = usePathname() ?? "/";
  const { userId, orgId } = useSignin();

  useEffect(() => {
    if (!apiKey) return;
    void load(apiKey, host || "https://us.i.posthog.com").then(posthog => {
      if (isPrivatePath(path)) posthog.stopSessionRecording();
      else posthog.startSessionRecording();
    });
  }, [apiKey, host, path]);

  useEffect(() => {
    if (!apiKey) return;
    void load(apiKey, host || "https://us.i.posthog.com").then(async posthog => {
      if (!userId) {
        if (posthog.get_property("$user_state") === "identified") posthog.reset();
        return;
      }
      posthog.identify(await opaque(userId));
      if (orgId) posthog.group("organisation", await opaque(orgId));
    });
  }, [apiKey, host, userId, orgId]);

  return null;
}
