/** Binding and setting names only. Values are supplied outside the repository. */
export const edgeBindings = ["ASSETS", "WORKSPACE_STATE", "WORKSPACE_TENANTS", "WORKSPACE_UPLOADS", "WORKSPACE_WORK"] as const;
export const edgeSigninSettings = [
  "TRIGGER_SIGNIN_ISSUER", "TRIGGER_SIGNIN_WORKSPACE_CLIENT_ID",
  "TRIGGER_SIGNIN_PROJECT_ID", "TRIGGER_SIGNIN_ORG_TENANTS",
] as const;
export const edgeOptionalSettings = [
  "NEXTAUTH_URL", "TRIGGER_SIGNIN_CLIENT_ID", "TERVORY_ADMIN_USER_IDS", "TANK_REGION",
  "TANK_URL_US", "TANK_URL_ZA", "TANK_API_KEY_US", "TANK_API_KEY_ZA",
  "TANK_CONTENT_API_KEY_US", "TANK_CONTENT_API_KEY_ZA", "WORKSPACE_MEMORY_ENABLED",
] as const;

export const edgeTankAccessSettings = ["TANK_ACCESS_CLIENT_ID", "TANK_ACCESS_CLIENT_SECRET", "TANK_WORKSPACE_ASSERTION_KEY"] as const;
