export const registrationKeys = ["heading", "first_name", "last_name", "email", "submit", "check_email",
  "registration_unavailable", "invalid_contact", "registration_limited"] as const;
export type RegistrationWording = Record<(typeof registrationKeys)[number], string>;

export function approvedRegistrationWording(): RegistrationWording | null {
  try {
    const entries = JSON.parse(process.env.CLIENT_SIGNON_APPROVED_WORDING ?? "{}");
    const pairs = registrationKeys.map(key => [key, entries["signon." + key]]);
    if (pairs.some(([, value]) => typeof value !== "string" || !value.trim())) return null;
    return Object.fromEntries(pairs) as RegistrationWording;
  } catch { return null; }
}
