// Address rules shared by server.mjs (file store) and the Worker (edge/worker.mjs).
const EMAIL =
  /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$/;

export function normalizeEmail(value) {
  if (typeof value !== "string") return null;
  const email = value.trim();
  if (email.length < 6 || email.length > 254) return null;
  if (/[\u0000-\u001F\u007F]/.test(email)) return null;
  if (!EMAIL.test(email)) return null;
  return email;
}
