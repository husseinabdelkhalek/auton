// Antigravity Pilot — Cloudflare Worker Update Server & Live Analytics Dashboard

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Authorization",
};

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      ...CORS_HEADERS,
    },
  });
}

function parseSemver(v) {
  const clean = String(v || "0.0.0").trim().replace(/^v/i, "");
  const parts = clean.split("-")[0].split(".").map((n) => parseInt(n, 10) || 0);
  return [parts[0] || 0, parts[1] || 0, parts[2] || 0];
}

function compareSemver(a, b) {
  const pa = parseSemver(a);
  const pb = parseSemver(b);
  for (let i = 0; i < 3; i++) {
    if (pa[i] > pb[i]) return 1;
    if (pa[i] < pb[i]) return -1;
  }
  return 0;
}

async function constantTimeEqual(a, b) {
  const enc = new TextEncoder();
  const ab = enc.encode(String(a || ""));
  const bb = enc.encode(String(b || ""));
  const [ah, bh] = await Promise.all([
    crypto.subtle.digest("SHA-256", ab),
    crypto.subtle.digest("SHA-256", bb),
  ]);
  const av = new Uint8Array(ah);
  const bv = new Uint8Array(bh);
  let diff = 0;
  for (let i = 0; i < av.length; i++) {
    diff |= av[i] ^ bv[i];
  }
  return diff === 0 && ab.length === bb.length && ab.length > 0;
}

async function isAdminAuthorized(request, env) {
  const secret = env.ADMIN_KEY;
  if (!secret) return false;
  const authHeader = request.headers.get("Authorization") || "";
  let candidate = "";
  if (authHeader.startsWith("Bearer ")) {
    candidate = authHeader.slice(7).trim();
  } else {
    const url = new URL(request.url);
    candidate = (url.searchParams.get("key") || "").trim();
  }
  if (!candidate) return false;
  return constantTimeEqual(candidate, secret);
}

function utcDayString(unixSec) {
  return new Date(unixSec * 1000).toISOString().slice(0, 10);
}

function sanitizeShort(val, maxLen = 64) {
  return String(val || "").trim().slice(0, maxLen);
}

async function recordHeartbeat(env, { install_id, app_version, os_version, install_type, country }) {
  const id = sanitizeShort(install_id, 80);
  if (!id) return false;
  const ver = sanitizeShort(app_version || "0.0.0", 32);
  const os = sanitizeShort(os_version || "", 80);
  const itype = ["setup", "portable", "source"].includes(install_type) ? install_type : "portable";
  const cc = sanitizeShort(country || "", 8);
  const now = Math.floor(Date.now() / 1000);
  const day = utcDayString(now);

  await env.DB.batch([
    env.DB.prepare(
      `INSERT INTO installations (install_id, app_version, os_version, install_type, country, first_seen_at, last_seen_at, total_pings)
       VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?6, 1)
       ON CONFLICT(install_id) DO UPDATE SET
         app_version = excluded.app_version,
         os_version = CASE WHEN excluded.os_version != '' THEN excluded.os_version ELSE installations.os_version END,
         install_type = excluded.install_type,
         country = CASE WHEN excluded.country != '' THEN excluded.country ELSE installations.country END,
         last_seen_at = excluded.last_seen_at,
         total_pings = installations.total_pings + 1`
    ).bind(id, ver, os, itype, cc, now),
    env.DB.prepare(
      `INSERT INTO daily_active (day, install_id, app_version)
       VALUES (?1, ?2, ?3)
       ON CONFLICT(day, install_id) DO UPDATE SET app_version = excluded.app_version`
    ).bind(day, id, ver),
  ]);
  return true;
}

async function handleHeartbeat(request, env) {
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "Invalid JSON body" }, 400);
  }
  const country = request.cf?.country || "";
  const ok = await recordHeartbeat(env, {
    install_id: body.install_id,
    app_version: body.app_version,
    os_version: body.os_version,
    install_type: body.install_type,
    country,
  });
  if (!ok) {
    return jsonResponse({ ok: false, error: "install_id is required" }, 400);
  }
  return jsonResponse({ ok: true, server_time: Math.floor(Date.now() / 1000) });
}

async function handleCheckUpdate(request, env, ctx) {
  const url = new URL(request.url);
  const currentVersion = sanitizeShort(url.searchParams.get("version") || "0.0.0", 32);
  const channel = sanitizeShort(url.searchParams.get("channel") || "stable", 24);
  const installType = sanitizeShort(url.searchParams.get("install_type") || "portable", 24);
  const installId = sanitizeShort(url.searchParams.get("install_id") || "", 80);
  const osVersion = sanitizeShort(url.searchParams.get("os_version") || "", 80);

  if (installId) {
    ctx.waitUntil(
      recordHeartbeat(env, {
        install_id: installId,
        app_version: currentVersion,
        os_version: osVersion,
        install_type: installType,
        country: request.cf?.country || "",
      }).catch(() => {})
    );
  }

  const { results } = await env.DB.prepare(
    `SELECT version, channel, release_notes, setup_url, setup_sha256, portable_url, portable_sha256,
            mandatory, min_supported_version, published_at
     FROM releases
     WHERE is_active = 1 AND channel = ?1`
  )
    .bind(channel)
    .all();

  if (!results || results.length === 0) {
    return jsonResponse({
      update_available: false,
      current_version: currentVersion,
      latest_version: currentVersion,
      channel,
    });
  }

  results.sort((a, b) => compareSemver(b.version, a.version));
  const latest = results[0];
  const hasUpdate = compareSemver(latest.version, currentVersion) > 0;
  const forceByMin =
    latest.min_supported_version &&
    compareSemver(latest.min_supported_version, currentVersion) > 0;

  let downloadUrl = "";
  let sha256 = "";
  let packageType = installType === "setup" ? "setup" : "portable";

  if (packageType === "setup" && latest.setup_url) {
    downloadUrl = latest.setup_url;
    sha256 = latest.setup_sha256 || "";
  } else if (latest.portable_url) {
    packageType = "portable";
    downloadUrl = latest.portable_url;
    sha256 = latest.portable_sha256 || "";
  } else if (latest.setup_url) {
    packageType = "setup";
    downloadUrl = latest.setup_url;
    sha256 = latest.setup_sha256 || "";
  }

  return jsonResponse({
    update_available: hasUpdate && Boolean(downloadUrl),
    current_version: currentVersion,
    latest_version: latest.version,
    channel: latest.channel,
    release_notes: latest.release_notes || "",
    mandatory: Boolean(latest.mandatory) || Boolean(forceByMin),
    download_url: downloadUrl,
    sha256,
    package_type: packageType,
    setup_url: latest.setup_url || "",
    setup_sha256: latest.setup_sha256 || "",
    portable_url: latest.portable_url || "",
    portable_sha256: latest.portable_sha256 || "",
    published_at: latest.published_at,
  });
}

async function handleUpdateEvent(request, env) {
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "Invalid JSON body" }, 400);
  }
  const installId = sanitizeShort(body.install_id, 80);
  const fromVer = sanitizeShort(body.from_version, 32);
  const toVer = sanitizeShort(body.to_version, 32);
  const status = ["started", "downloaded", "completed", "failed"].includes(body.status)
    ? body.status
    : "started";
  if (!installId || !toVer) {
    return jsonResponse({ ok: false, error: "install_id and to_version required" }, 400);
  }
  const now = Math.floor(Date.now() / 1000);
  await env.DB.prepare(
    `INSERT INTO update_events (install_id, from_version, to_version, status, created_at)
     VALUES (?1, ?2, ?3, ?4, ?5)`
  )
    .bind(installId, fromVer, toVer, status, now)
    .run();
  return jsonResponse({ ok: true });
}

async function handleAdminStats(env) {
  const now = Math.floor(Date.now() / 1000);
  const onlineCutoff = now - 900; // 15 minutes
  const h24Cutoff = now - 86400;
  const d7Cutoff = now - 86400 * 7;
  const d30Cutoff = now - 86400 * 30;
  const trendStartDay = utcDayString(now - 86400 * 13);

  const [
    summaryRow,
    versionsRes,
    countriesRes,
    typesRes,
    trendRes,
    releasesRes,
    eventsRes,
  ] = await Promise.all([
    env.DB.prepare(
      `SELECT
         COUNT(*) AS total_installs,
         SUM(CASE WHEN last_seen_at >= ?1 THEN 1 ELSE 0 END) AS online_now,
         SUM(CASE WHEN last_seen_at >= ?2 THEN 1 ELSE 0 END) AS active_24h,
         SUM(CASE WHEN last_seen_at >= ?3 THEN 1 ELSE 0 END) AS active_7d,
         SUM(CASE WHEN last_seen_at >= ?4 THEN 1 ELSE 0 END) AS active_30d
       FROM installations`
    )
      .bind(onlineCutoff, h24Cutoff, d7Cutoff, d30Cutoff)
      .first(),
    env.DB.prepare(
      `SELECT app_version,
              COUNT(*) AS count,
              SUM(CASE WHEN last_seen_at >= ?1 THEN 1 ELSE 0 END) AS online_count
       FROM installations
       GROUP BY app_version
       ORDER BY count DESC`
    )
      .bind(onlineCutoff)
      .all(),
    env.DB.prepare(
      `SELECT COALESCE(NULLIF(country, ''), 'Unknown') AS country, COUNT(*) AS count
       FROM installations
       GROUP BY country
       ORDER BY count DESC
       LIMIT 15`
    ).all(),
    env.DB.prepare(
      `SELECT install_type, COUNT(*) AS count
       FROM installations
       GROUP BY install_type
       ORDER BY count DESC`
    ).all(),
    env.DB.prepare(
      `SELECT day, COUNT(*) AS dau
       FROM daily_active
       WHERE day >= ?1
       GROUP BY day
       ORDER BY day ASC`
    )
      .bind(trendStartDay)
      .all(),
    env.DB.prepare(
      `SELECT version, channel, release_notes, setup_url, setup_sha256,
              portable_url, portable_sha256, mandatory, min_supported_version,
              is_active, published_at
       FROM releases`
    ).all(),
    env.DB.prepare(
      `SELECT id, install_id, from_version, to_version, status, created_at
       FROM update_events
       ORDER BY id DESC
       LIMIT 20`
    ).all(),
  ]);

  const releases = (releasesRes.results || []).sort((a, b) =>
    compareSemver(b.version, a.version)
  );

  // Fill 14-day trend with zeros for missing days
  const trendMap = new Map((trendRes.results || []).map((r) => [r.day, r.dau]));
  const dailyTrend = [];
  for (let i = 13; i >= 0; i--) {
    const d = utcDayString(now - i * 86400);
    dailyTrend.push({ day: d, dau: trendMap.get(d) || 0 });
  }

  return jsonResponse({
    server_time: now,
    summary: {
      online_now: Number(summaryRow?.online_now || 0),
      active_24h: Number(summaryRow?.active_24h || 0),
      active_7d: Number(summaryRow?.active_7d || 0),
      active_30d: Number(summaryRow?.active_30d || 0),
      total_installs: Number(summaryRow?.total_installs || 0),
    },
    versions: versionsRes.results || [],
    countries: countriesRes.results || [],
    install_types: typesRes.results || [],
    daily_trend: dailyTrend,
    releases,
    recent_updates: eventsRes.results || [],
  });
}

async function handlePublishRelease(request, env) {
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "Invalid JSON body" }, 400);
  }
  const version = sanitizeShort(body.version, 32).replace(/^v/i, "");
  if (!/^\d+\.\d+\.\d+/.test(version)) {
    return jsonResponse({ ok: false, error: "Valid semver version (e.g. 0.3.1) is required" }, 400);
  }
  const channel = sanitizeShort(body.channel || "stable", 24);
  const releaseNotes = String(body.release_notes || "").slice(0, 4000);
  const setupUrl = String(body.setup_url || "").trim().slice(0, 1024);
  const setupSha = sanitizeShort(body.setup_sha256 || "", 128).toLowerCase();
  const portableUrl = String(body.portable_url || "").trim().slice(0, 1024);
  const portableSha = sanitizeShort(body.portable_sha256 || "", 128).toLowerCase();
  const mandatory = body.mandatory ? 1 : 0;
  const minSupported = sanitizeShort(body.min_supported_version || "", 32);
  const now = Math.floor(Date.now() / 1000);

  if (!setupUrl && !portableUrl) {
    return jsonResponse({ ok: false, error: "At least one download URL (setup_url or portable_url) is required" }, 400);
  }

  await env.DB.prepare(
    `INSERT INTO releases (version, channel, release_notes, setup_url, setup_sha256, portable_url, portable_sha256, mandatory, min_supported_version, is_active, published_at)
     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, 1, ?10)
     ON CONFLICT(version) DO UPDATE SET
       channel = excluded.channel,
       release_notes = excluded.release_notes,
       setup_url = excluded.setup_url,
       setup_sha256 = excluded.setup_sha256,
       portable_url = excluded.portable_url,
       portable_sha256 = excluded.portable_sha256,
       mandatory = excluded.mandatory,
       min_supported_version = excluded.min_supported_version,
       is_active = 1,
       published_at = excluded.published_at`
  )
    .bind(
      version,
      channel,
      releaseNotes,
      setupUrl,
      setupSha,
      portableUrl,
      portableSha,
      mandatory,
      minSupported,
      now
    )
    .run();

  return jsonResponse({ ok: true, version, published_at: now });
}

async function handleDeleteRelease(version, env) {
  const clean = sanitizeShort(decodeURIComponent(version), 32);
  if (!clean) return jsonResponse({ ok: false, error: "Version required" }, 400);
  await env.DB.prepare("DELETE FROM releases WHERE version = ?1").bind(clean).run();
  return jsonResponse({ ok: true, deleted: clean });
}

function renderDashboardHtml() {
  return `<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Auton — لوحة التحكم والتحديثات</title>
  <style>
    :root {
      --bg: #0c0d11;
      --surface: rgba(255, 255, 255, 0.045);
      --border: rgba(255, 255, 255, 0.09);
      --text: #f5f5f7;
      --muted: rgba(235, 235, 245, 0.58);
      --accent: #30d158;
      --blue: #0a84ff;
      --amber: #ffd60a;
      --red: #ff453a;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif;
      background: radial-gradient(circle at top right, #171c28 0%, var(--bg) 55%);
      color: var(--text);
      min-height: 100vh;
      padding: 24px;
    }
    .container { max-width: 1120px; margin: 0 auto; }
    header {
      display: flex; align-items: center; justify-content: space-between;
      gap: 16px; flex-wrap: wrap; margin-bottom: 24px;
      padding: 16px 20px; border-radius: 16px;
      background: var(--surface); border: 1px solid var(--border);
      backdrop-filter: blur(18px);
    }
    .brand { display: flex; align-items: center; gap: 12px; }
    .brand h1 { margin: 0; font-size: 18px; font-weight: 600; }
    .live-badge {
      display: inline-flex; align-items: center; gap: 6px;
      font-size: 12px; color: var(--accent);
      background: rgba(48, 209, 88, 0.12);
      border: 1px solid rgba(48, 209, 88, 0.28);
      padding: 4px 10px; border-radius: 999px;
    }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 8px var(--accent); }
    .controls { display: flex; gap: 8px; align-items: center; }
    button {
      background: rgba(255,255,255,0.08); color: var(--text);
      border: 1px solid var(--border); border-radius: 10px;
      padding: 8px 14px; font-size: 13px; cursor: pointer;
      transition: background 0.15s;
    }
    button:hover { background: rgba(255,255,255,0.14); }
    button.primary { background: var(--blue); border-color: var(--blue); font-weight: 600; }
    button.primary:hover { background: #1e90ff; }
    button.danger { background: rgba(255, 69, 58, 0.14); color: #ff6961; border-color: rgba(255, 69, 58, 0.3); }
    .auth-box {
      max-width: 440px; margin: 90px auto; padding: 28px;
      border-radius: 18px; background: var(--surface); border: 1px solid var(--border);
      text-align: center;
    }
    input, textarea, select {
      width: 100%; padding: 10px 12px; border-radius: 10px;
      background: rgba(0,0,0,0.35); color: var(--text);
      border: 1px solid var(--border); font-family: inherit; font-size: 13px;
    }
    input:focus, textarea:focus { outline: none; border-color: var(--blue); }
    .grid-4 {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 14px; margin-bottom: 18px;
    }
    .grid-2 {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
      gap: 16px; margin-bottom: 18px;
    }
    .card {
      padding: 18px 20px; border-radius: 16px;
      background: var(--surface); border: 1px solid var(--border);
    }
    .stat-label { font-size: 12.5px; color: var(--muted); margin-bottom: 8px; }
    .stat-value { font-size: 32px; font-weight: 700; letter-spacing: -0.5px; }
    .stat-sub { font-size: 11.5px; color: var(--muted); margin-top: 4px; }
    .card h2 { margin: 0 0 14px 0; font-size: 15px; font-weight: 600; }
    .chart {
      display: flex; align-items: flex-end; gap: 6px; height: 130px;
      padding-top: 16px;
    }
    .bar-col { flex: 1; display: flex; flex-direction: column; align-items: center; gap: 6px; height: 100%; justify-content: flex-end; }
    .bar {
      width: 100%; min-height: 4px; border-radius: 6px 6px 2px 2px;
      background: linear-gradient(180deg, #0a84ff, rgba(10,132,255,0.35));
      transition: height 0.25s;
    }
    .bar-val { font-size: 10.5px; color: var(--muted); }
    .bar-day { font-size: 10px; color: var(--muted); direction: ltr; }
    .list-row {
      display: flex; align-items: center; justify-content: space-between;
      padding: 8px 0; border-bottom: 1px solid rgba(255,255,255,0.06);
      font-size: 13px;
    }
    .list-row:last-child { border-bottom: none; }
    .pill {
      padding: 2px 8px; border-radius: 999px; font-size: 11.5px;
      background: rgba(255,255,255,0.08);
    }
    .pill.green { background: rgba(48,209,88,0.16); color: var(--accent); }
    .form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .form-grid .full { grid-column: 1 / -1; }
    label { display: block; font-size: 12px; color: var(--muted); margin-bottom: 5px; }
    .hidden { display: none !important; }
    .ltr { direction: ltr; text-align: left; }
    .msg { font-size: 12.5px; margin-top: 10px; min-height: 18px; }
    table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
    th, td { padding: 9px 8px; text-align: right; border-bottom: 1px solid rgba(255,255,255,0.06); }
    th { color: var(--muted); font-weight: 500; }
  </style>
</head>
<body>
  <div class="container">
    <div id="authView" class="auth-box hidden">
      <h2 style="margin-top:0">لوحة تحكم Auton</h2>
      <p style="color:var(--muted);font-size:13px;margin-bottom:18px">أدخل مفتاح الإدارة (Admin Key) لمتابعة المستخدمين وإصدار التحديثات</p>
      <input id="keyInput" type="password" placeholder="Admin Key..." class="ltr" />
      <button class="primary" style="width:100%;margin-top:12px" onclick="saveKey()">دخول</button>
      <div id="authErr" class="msg" style="color:var(--red)"></div>
    </div>

    <div id="appView" class="hidden">
      <header>
        <div class="brand">
          <h1>Auton — التحديثات والمستخدمين</h1>
          <span class="live-badge"><span class="dot"></span> مباشر</span>
        </div>
        <div class="controls">
          <span id="lastSync" style="font-size:12px;color:var(--muted)"></span>
          <button onclick="loadStats()">تحديث البيانات</button>
          <button onclick="logout()">تسجيل خروج</button>
        </div>
      </header>

      <div class="grid-4">
        <div class="card">
          <div class="stat-label">متصل الآن (آخر 15 دقيقة)</div>
          <div class="stat-value" id="sOnline" style="color:var(--accent)">0</div>
          <div class="stat-sub">يستخدمون التطبيق حالياً</div>
        </div>
        <div class="card">
          <div class="stat-label">نشط اليوم (آخر 24 ساعة)</div>
          <div class="stat-value" id="s24h">0</div>
          <div class="stat-sub">مستخدمين فريدين</div>
        </div>
        <div class="card">
          <div class="stat-label">نشط هذا الأسبوع (7 أيام)</div>
          <div class="stat-value" id="s7d">0</div>
          <div class="stat-sub">آخر 30 يوم: <span id="s30d">0</span></div>
        </div>
        <div class="card">
          <div class="stat-label">إجمالي الأجهزة المثبتة</div>
          <div class="stat-value" id="sTotal" style="color:var(--blue)">0</div>
          <div class="stat-sub">إجمالي التثبيتات الفريدة</div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <h2>المستخدمين النشطين يومياً (آخر 14 يوم)</h2>
          <div id="trendChart" class="chart"></div>
        </div>
        <div class="card">
          <h2>توزيع الإصدارات</h2>
          <div id="versionsList"></div>
          <h2 style="margin-top:18px">الدول / نوع التثبيت</h2>
          <div id="metaList"></div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <h2>نشر تحديث جديد</h2>
          <div class="form-grid">
            <div>
              <label>رقم الإصدار (مثال: 0.3.1)</label>
              <input id="fVer" placeholder="0.3.1" class="ltr" />
            </div>
            <div>
              <label>القناة</label>
              <select id="fChan">
                <option value="stable">stable</option>
                <option value="beta">beta</option>
              </select>
            </div>
            <div class="full">
              <label>رابط ملف Portable ZIP (من GitHub Releases)</label>
              <input id="fPortUrl" placeholder="https://github.com/husseinabdelkhalek/auton/releases/download/v0.3.1/Auton-v0.3.1-Windows-Portable.zip" class="ltr" />
            </div>
            <div class="full">
              <label>SHA-256 لملف Portable ZIP (اختياري لكن مفضل)</label>
              <input id="fPortSha" placeholder="sha256 hex..." class="ltr" />
            </div>
            <div class="full">
              <label>رابط ملف Setup EXE (اختياري)</label>
              <input id="fSetupUrl" placeholder="https://github.com/husseinabdelkhalek/auton/releases/download/v0.3.1/Auton-Setup-0.3.1.exe" class="ltr" />
            </div>
            <div class="full">
              <label>SHA-256 لملف Setup EXE (اختياري)</label>
              <input id="fSetupSha" placeholder="sha256 hex..." class="ltr" />
            </div>
            <div class="full">
              <label>ملاحظات التحديث (تظهر للمستخدم)</label>
              <textarea id="fNotes" rows="3" placeholder="- تحسين السرعة&#10;- إصلاحات جديدة"></textarea>
            </div>
            <div class="full" style="display:flex;align-items:center;justify-content:space-between;gap:10px">
              <label style="display:flex;align-items:center;gap:6px;margin:0;cursor:pointer">
                <input id="fMandatory" type="checkbox" style="width:auto" /> تحديث إجباري
              </label>
              <button class="primary" onclick="publishRelease()">نشر التحديث الآن</button>
            </div>
          </div>
          <div id="pubMsg" class="msg"></div>
        </div>

        <div class="card">
          <h2>الإصدارات المنشورة</h2>
          <div id="releasesTable"></div>
        </div>
      </div>
    </div>
  </div>

  <script>
    const KEY_STORAGE = "ag_pilot_admin_key";
    let timer = null;

    function getKey() { return localStorage.getItem(KEY_STORAGE) || ""; }
    function saveKey() {
      const k = document.getElementById("keyInput").value.trim();
      if (!k) return;
      localStorage.setItem(KEY_STORAGE, k);
      init();
    }
    function logout() {
      localStorage.removeItem(KEY_STORAGE);
      if (timer) clearInterval(timer);
      document.getElementById("appView").classList.add("hidden");
      document.getElementById("authView").classList.remove("hidden");
    }

    async function api(path, opts = {}) {
      const res = await fetch(path, {
        ...opts,
        headers: {
          "Authorization": "Bearer " + getKey(),
          "Content-Type": "application/json",
          ...(opts.headers || {}),
        },
      });
      if (res.status === 401 || res.status === 403) {
        throw new Error("AUTH_FAILED");
      }
      return res.json();
    }

    function esc(s) {
      return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }

    async function loadStats() {
      try {
        const data = await api("/api/admin/stats");
        document.getElementById("authView").classList.add("hidden");
        document.getElementById("appView").classList.remove("hidden");

        document.getElementById("sOnline").textContent = data.summary.online_now;
        document.getElementById("s24h").textContent = data.summary.active_24h;
        document.getElementById("s7d").textContent = data.summary.active_7d;
        document.getElementById("s30d").textContent = data.summary.active_30d;
        document.getElementById("sTotal").textContent = data.summary.total_installs;
        document.getElementById("lastSync").textContent = "آخر تحديث: " + new Date().toLocaleTimeString("ar-EG");

        // Trend chart
        const maxDau = Math.max(1, ...data.daily_trend.map(x => x.dau));
        document.getElementById("trendChart").innerHTML = data.daily_trend.map(x => {
          const h = Math.max(6, Math.round((x.dau / maxDau) * 95));
          return '<div class="bar-col">' +
            '<div class="bar-val">' + x.dau + '</div>' +
            '<div class="bar" style="height:' + h + 'px"></div>' +
            '<div class="bar-day">' + x.day.slice(5) + '</div>' +
          '</div>';
        }).join("");

        // Versions
        document.getElementById("versionsList").innerHTML = data.versions.length
          ? data.versions.map(v =>
              '<div class="list-row"><span>v' + esc(v.app_version) + '</span>' +
              '<span><span class="pill green">' + v.online_count + ' متصل</span> <span class="pill">' + v.count + ' جهاز</span></span></div>'
            ).join("")
          : '<div style="color:var(--muted);font-size:13px">لا توجد بيانات بعد</div>';

        // Countries + Install types
        const cHtml = data.countries.slice(0, 6).map(c =>
          '<span class="pill" style="margin-left:6px">' + esc(c.country) + ': ' + c.count + '</span>'
        ).join("");
        const tHtml = data.install_types.map(t =>
          '<span class="pill" style="margin-left:6px">' + esc(t.install_type) + ': ' + t.count + '</span>'
        ).join("");
        document.getElementById("metaList").innerHTML =
          '<div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px">' + (cHtml || '<span style="color:var(--muted);font-size:12px">—</span>') + '</div>' +
          '<div style="display:flex;flex-wrap:wrap;gap:6px">' + (tHtml || '') + '</div>';

        // Releases table
        document.getElementById("releasesTable").innerHTML = data.releases.length
          ? '<table><thead><tr><th>الإصدار</th><th>القناة</th><th>الروابط</th><th></th></tr></thead><tbody>' +
            data.releases.map(r =>
              '<tr>' +
              '<td class="ltr"><b>v' + esc(r.version) + '</b>' + (r.mandatory ? ' <span class="pill" style="color:var(--amber)">إجباري</span>' : '') + '</td>' +
              '<td><span class="pill">' + esc(r.channel) + '</span></td>' +
              '<td>' +
                (r.portable_url ? '<a href="' + esc(r.portable_url) + '" target="_blank" style="color:var(--blue);margin-left:8px">ZIP</a>' : '') +
                (r.setup_url ? '<a href="' + esc(r.setup_url) + '" target="_blank" style="color:var(--blue)">Setup</a>' : '') +
              '</td>' +
              '<td><button class="danger" style="padding:4px 9px;font-size:11.5px" onclick="deleteRelease(\\'' + esc(r.version) + '\\')">حذف</button></td>' +
              '</tr>'
            ).join("") + '</tbody></table>'
          : '<div style="color:var(--muted);font-size:13px">لم يتم نشر أي إصدارات بعد.</div>';
      } catch (e) {
        if (e.message === "AUTH_FAILED") {
          document.getElementById("authErr").textContent = "مفتاح الإدارة غير صحيح";
          logout();
        }
      }
    }

    async function publishRelease() {
      const msg = document.getElementById("pubMsg");
      msg.style.color = "var(--muted)";
      msg.textContent = "جاري النشر...";
      try {
        const res = await api("/api/admin/releases", {
          method: "POST",
          body: JSON.stringify({
            version: document.getElementById("fVer").value.trim(),
            channel: document.getElementById("fChan").value,
            portable_url: document.getElementById("fPortUrl").value.trim(),
            portable_sha256: document.getElementById("fPortSha").value.trim(),
            setup_url: document.getElementById("fSetupUrl").value.trim(),
            setup_sha256: document.getElementById("fSetupSha").value.trim(),
            release_notes: document.getElementById("fNotes").value.trim(),
            mandatory: document.getElementById("fMandatory").checked,
          }),
        });
        if (!res.ok) {
          msg.style.color = "var(--red)";
          msg.textContent = res.error || "فشل النشر";
          return;
        }
        msg.style.color = "var(--accent)";
        msg.textContent = "تم نشر الإصدار v" + res.version + " بنجاح!";
        loadStats();
      } catch (e) {
        msg.style.color = "var(--red)";
        msg.textContent = "خطأ أثناء النشر";
      }
    }

    async function deleteRelease(ver) {
      if (!confirm("حذف الإصدار v" + ver + "؟")) return;
      await api("/api/admin/releases/" + encodeURIComponent(ver), { method: "DELETE" });
      loadStats();
    }

    function init() {
      const urlKey = new URLSearchParams(location.search).get("key");
      if (urlKey) {
        localStorage.setItem(KEY_STORAGE, urlKey);
        history.replaceState({}, "", location.pathname);
      }
      if (!getKey()) {
        document.getElementById("authView").classList.remove("hidden");
        return;
      }
      loadStats();
      if (timer) clearInterval(timer);
      timer = setInterval(loadStats, 30000);
    }
    init();
  </script>
</body>
</html>`;
}

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }

    const url = new URL(request.url);
    const path = url.pathname;

    try {
      if (path === "/health") {
        return jsonResponse({ ok: true, service: "antigravity-pilot-updates" });
      }
      if (path === "/" || path === "/dashboard") {
        return new Response(renderDashboardHtml(), {
          headers: { "Content-Type": "text/html; charset=utf-8" },
        });
      }
      if (path === "/api/heartbeat" && request.method === "POST") {
        return await handleHeartbeat(request, env);
      }
      if (path === "/api/check-update" && request.method === "GET") {
        return await handleCheckUpdate(request, env, ctx);
      }
      if (path === "/api/update-event" && request.method === "POST") {
        return await handleUpdateEvent(request, env);
      }

      // Admin routes
      if (path.startsWith("/api/admin/")) {
        const authed = await isAdminAuthorized(request, env);
        if (!authed) {
          return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
        }
        if (path === "/api/admin/stats" && request.method === "GET") {
          return await handleAdminStats(env);
        }
        if (path === "/api/admin/releases" && request.method === "POST") {
          return await handlePublishRelease(request, env);
        }
        if (path.startsWith("/api/admin/releases/") && request.method === "DELETE") {
          const ver = path.slice("/api/admin/releases/".length);
          return await handleDeleteRelease(ver, env);
        }
      }

      return jsonResponse({ ok: false, error: "Not found" }, 404);
    } catch (err) {
      console.error(JSON.stringify({ event: "worker_error", path, error: String(err) }));
      return jsonResponse({ ok: false, error: "Internal server error" }, 500);
    }
  },
};
