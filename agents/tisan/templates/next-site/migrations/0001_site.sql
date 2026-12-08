-- Contact enquiries and quote requests, kept in the site's own D1 database.
CREATE TABLE IF NOT EXISTS enquiries (
  submission TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  email TEXT NOT NULL,
  message TEXT NOT NULL,
  received INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS quotes (
  submission TEXT PRIMARY KEY,
  request TEXT NOT NULL,
  received INTEGER NOT NULL
);
-- Rate limit: one row per accepted request, per form, per sender bucket.
CREATE TABLE IF NOT EXISTS visits (
  form TEXT NOT NULL,
  bucket TEXT NOT NULL,
  received INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS visits_received ON visits(form, received);
