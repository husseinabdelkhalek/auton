-- Antigravity Pilot — Update & Analytics D1 Schema

CREATE TABLE IF NOT EXISTS installations (
  install_id TEXT PRIMARY KEY,
  app_version TEXT NOT NULL,
  os_version TEXT DEFAULT '',
  install_type TEXT DEFAULT 'portable',
  country TEXT DEFAULT '',
  first_seen_at INTEGER NOT NULL,
  last_seen_at INTEGER NOT NULL,
  total_pings INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_installations_last_seen ON installations(last_seen_at);
CREATE INDEX IF NOT EXISTS idx_installations_version ON installations(app_version);

CREATE TABLE IF NOT EXISTS daily_active (
  day TEXT NOT NULL,
  install_id TEXT NOT NULL,
  app_version TEXT NOT NULL,
  PRIMARY KEY (day, install_id)
);

CREATE INDEX IF NOT EXISTS idx_daily_active_day ON daily_active(day);

CREATE TABLE IF NOT EXISTS releases (
  version TEXT PRIMARY KEY,
  channel TEXT NOT NULL DEFAULT 'stable',
  release_notes TEXT DEFAULT '',
  setup_url TEXT DEFAULT '',
  setup_sha256 TEXT DEFAULT '',
  portable_url TEXT DEFAULT '',
  portable_sha256 TEXT DEFAULT '',
  mandatory INTEGER NOT NULL DEFAULT 0,
  min_supported_version TEXT DEFAULT '',
  is_active INTEGER NOT NULL DEFAULT 1,
  published_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS update_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  install_id TEXT NOT NULL,
  from_version TEXT NOT NULL,
  to_version TEXT NOT NULL,
  status TEXT NOT NULL,
  created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_update_events_created ON update_events(created_at);
