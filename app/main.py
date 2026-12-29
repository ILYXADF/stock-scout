import logging
import time
import uuid

from fastapi import FastAPI, Request, Response

from app.api.health import router as health_router
from app.api.rules import router as api_router
from app.config import get_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

settings = get_settings()

TAGS_METADATA = [
    {"name": "health", "description": "Service, PostgreSQL, and Redis health checks."},
    {
        "name": "rules",
        "description": "Create, query, update, pause, resume, and delete alert rules.",
    },
    {"name": "events", "description": "Paginated alert trigger and email delivery history."},
    {"name": "dev", "description": "Manual evaluation triggers for local demos and testing."},
]

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "Dockerized stock price monitoring and alerting service with "
        "cooldown state machine, Celery workers, PostgreSQL, and Redis."
    ),
    openapi_tags=TAGS_METADATA,
)


class _VercelPathRewriteMiddleware:
    """Restore original request path when Vercel rewrites `/(.*)` -> `/api/index.py?__path=$1`."""

    def __init__(self, inner_app) -> None:
        self.inner_app = inner_app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") == "http":
            from urllib.parse import parse_qsl, urlencode

            qs = scope.get("query_string", b"").decode("latin-1")
            pairs = parse_qsl(qs, keep_blank_values=True)
            rewritten = None
            kept: list[tuple[str, str]] = []
            for k, v in pairs:
                if k == "__path":
                    rewritten = v
                else:
                    kept.append((k, v))
            if rewritten is not None:
                scope = dict(scope)
                scope["path"] = "/" + rewritten.lstrip("/")
                scope["raw_path"] = scope["path"].encode("latin-1")
                scope["query_string"] = urlencode(kept).encode("latin-1")
        await self.inner_app(scope, receive, send)


app.add_middleware(_VercelPathRewriteMiddleware)


@app.middleware("http")
async def request_context_middleware(request: Request, call_next) -> Response:
    """Attach X-Request-ID and X-Process-Time-Ms headers and log request timings."""
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.2f}"
    logger.info(
        "%s %s -> %d (%.2fms) request_id=%s",
        request.method,
        request.url.path,
        response.status_code,
        elapsed_ms,
        request_id,
    )
    return response


from fastapi.responses import HTMLResponse, JSONResponse

from app import models as _models  # noqa: F401, E402
from app.db import Base, engine  # noqa: E402

if settings.database_url.startswith("sqlite"):
    Base.metadata.create_all(bind=engine)

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Stock Scout &amp; Alerting Service</title>
  <style>
    :root { --bg:#070b14; --panel:#0f172a; --border:#25344f; --text:#f8fafc; --muted:#94a3b8; --accent:#38bdf8; --green:#22c55e; --amber:#f59e0b; --red:#ef4444; }
    * { box-sizing:border-box; font-family:'Inter','Segoe UI',system-ui,sans-serif; }
    body { margin:0; background:radial-gradient(circle at 15% 0%, #0f1f3d 0%, var(--bg) 55%); color:var(--text); min-height:100vh; }
    .wrap { max-width:1120px; margin:0 auto; padding:24px 18px 48px; }
    header { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:20px; }
    h1 { margin:0; font-size:1.55rem; }
    .sub { margin:4px 0 0; color:var(--muted); font-size:0.9rem; }
    .nav-links { display:flex; gap:8px; flex-wrap:wrap; }
    .btn, a.btn { background:#1e293b; color:#f8fafc; border:1px solid #334155; border-radius:9px; padding:8px 13px; font-size:0.84rem; font-weight:700; text-decoration:none; cursor:pointer; }
    .btn:hover { border-color:var(--accent); }
    .btn.primary { background:linear-gradient(135deg,#2563eb,#0284c7); border-color:#38bdf8; }
    .btn.danger { background:rgba(239,68,68,0.16); border-color:#ef4444; color:#fecaca; }
    .grid { display:grid; grid-template-columns:340px 1fr; gap:18px; align-items:start; }
    @media (max-width:860px) { .grid { grid-template-columns:1fr; } }
    .card { background:rgba(15,23,42,0.92); border:1px solid var(--border); border-radius:14px; padding:16px; margin-bottom:16px; }
    .card h2 { margin:0 0 12px; font-size:0.95rem; text-transform:uppercase; letter-spacing:0.06em; color:#cbd5e1; }
    .field { margin-bottom:10px; }
    .field label { display:block; font-size:0.78rem; color:var(--muted); font-weight:600; margin-bottom:4px; }
    input, select { width:100%; background:#1e293b; color:var(--text); border:1px solid #334155; border-radius:8px; padding:8px 10px; font-size:0.88rem; }
    .row2 { display:grid; grid-template-columns:1fr 1fr; gap:8px; }
    .status-pill { display:inline-block; padding:3px 9px; border-radius:999px; font-size:0.74rem; font-weight:800; }
    .ARMED { background:rgba(34,197,94,0.18); color:#86efac; border:1px solid #22c55e; }
    .COOLDOWN { background:rgba(245,158,11,0.18); color:#fde68a; border:1px solid #f59e0b; }
    .PAUSED { background:rgba(148,163,184,0.18); color:#cbd5e1; border:1px solid #64748b; }
    table { width:100%; border-collapse:collapse; font-size:0.84rem; }
    th, td { padding:9px 8px; border-bottom:1px solid #1e293b; text-align:left; }
    th { color:var(--muted); font-size:0.74rem; text-transform:uppercase; }
    .msg { font-size:0.84rem; padding:8px 10px; border-radius:8px; margin-top:8px; display:none; }
    .msg.ok { background:rgba(34,197,94,0.15); border:1px solid #22c55e; color:#bbf7d0; }
    .msg.err { background:rgba(239,68,68,0.15); border:1px solid #ef4444; color:#fecaca; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>📈 Stock Scout &amp; Alerting Service</h1>
        <p class="sub">Real-time price threshold &amp; rolling percentage alert engine with cooldown state machine</p>
      </div>
      <div class="nav-links">
        <span id="healthBadge" class="status-pill ARMED">Checking health...</span>
        <a class="btn" href="/docs">Swagger API Docs</a>
        <a class="btn" href="/health">Health JSON</a>
      </div>
    </header>

    <div class="grid">
      <div>
        <section class="card">
          <h2>Create Alert Rule</h2>
          <div class="field"><label>Ticker Symbol</label><input id="sym" value="AAPL" placeholder="AAPL, NVDA, MSFT" /></div>
          <div class="field"><label>Alert Email</label><input id="email" type="email" value="investor@example.com" /></div>
          <div class="field">
            <label>Rule Type</label>
            <select id="ruleType">
              <option value="PRICE_ABOVE">PRICE_ABOVE</option>
              <option value="PRICE_BELOW">PRICE_BELOW</option>
              <option value="PCT_CHANGE_UP">PCT_CHANGE_UP</option>
              <option value="PCT_CHANGE_DOWN">PCT_CHANGE_DOWN</option>
            </select>
          </div>
          <div class="row2 field">
            <div><label>Threshold</label><input id="threshold" type="number" step="0.01" value="200.00" /></div>
            <div><label>Cooldown (min)</label><input id="cooldown" type="number" min="1" value="60" /></div>
          </div>
          <div class="field" id="winWrap" style="display:none;"><label>Window (minutes)</label><input id="windowMin" type="number" min="1" value="60" /></div>
          <button class="btn primary" style="width:100%;" onclick="createRule()">Create Alert Rule</button>
          <div id="createMsg" class="msg"></div>
        </section>

        <section class="card">
          <h2>Run Evaluation Cycle</h2>
          <p class="sub" style="margin-bottom:10px;">Evaluate all armed rules now using mock/Finnhub quotes or an optional price override.</p>
          <div class="row2 field">
            <div><label>Override Symbol</label><input id="ovSym" placeholder="e.g. AAPL" /></div>
            <div><label>Override Price ($)</label><input id="ovPrice" type="number" step="0.01" placeholder="e.g. 250" /></div>
          </div>
          <button class="btn primary" style="width:100%;" onclick="evaluateNow()">Evaluate Rules Now</button>
          <div id="evalMsg" class="msg"></div>
        </section>
      </div>

      <div>
        <section class="card">
          <h2>Active Alert Rules</h2>
          <div style="overflow-x:auto;">
            <table>
              <thead><tr><th>Symbol</th><th>Rule</th><th>Threshold</th><th>Status</th><th>Actions</th></tr></thead>
              <tbody id="rulesBody"><tr><td colspan="5" style="color:#94a3b8;">Loading...</td></tr></tbody>
            </table>
          </div>
        </section>

        <section class="card">
          <h2>Triggered Alert Events</h2>
          <div style="overflow-x:auto;">
            <table>
              <thead><tr><th>Symbol</th><th>Price</th><th>Delivery</th><th>Triggered At</th></tr></thead>
              <tbody id="eventsBody"><tr><td colspan="4" style="color:#94a3b8;">No events yet.</td></tr></tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  </div>

  <script>
    document.getElementById('ruleType').addEventListener('change', (e) => {
      document.getElementById('winWrap').style.display = e.target.value.startsWith('PCT_') ? 'block' : 'none';
    });

    function showMsg(id, text, ok) {
      const el = document.getElementById(id);
      el.textContent = text;
      el.className = 'msg ' + (ok ? 'ok' : 'err');
      el.style.display = 'block';
    }

    async function refreshAll() {
      try {
        const h = await fetch('/health').then(r => r.json());
        const b = document.getElementById('healthBadge');
        b.textContent = `Health: ${h.status.toUpperCase()} · DB: ${h.database}`;
        b.className = 'status-pill ' + (h.status === 'ok' ? 'ARMED' : 'COOLDOWN');
      } catch (e) {}

      const rules = await fetch('/api/v1/rules').then(r => r.json());
      const rb = document.getElementById('rulesBody');
      if (!rules.length) {
        rb.innerHTML = '<tr><td colspan="5" style="color:#94a3b8;">No alert rules yet — create one on the left!</td></tr>';
      } else {
        rb.innerHTML = rules.map(r => `
          <tr>
            <td><b>${r.symbol}</b></td>
            <td>${r.rule_type}</td>
            <td>${Number(r.threshold_value).toFixed(2)}</td>
            <td><span class="status-pill ${r.status}">${r.status}</span></td>
            <td style="display:flex;gap:6px;">
              <button class="btn" onclick="toggleRule('${r.id}','${r.status === 'PAUSED' ? 'ARMED' : 'PAUSED'}')">${r.status === 'PAUSED' ? 'Resume' : 'Pause'}</button>
              <button class="btn danger" onclick="deleteRule('${r.id}')">Delete</button>
            </td>
          </tr>`).join('');
      }

      const evData = await fetch('/api/v1/events').then(r => r.json());
      const eb = document.getElementById('eventsBody');
      const items = evData.items || [];
      if (!items.length) {
        eb.innerHTML = '<tr><td colspan="4" style="color:#94a3b8;">No alert events triggered yet.</td></tr>';
      } else {
        eb.innerHTML = items.map(ev => `
          <tr>
            <td><b>${ev.symbol}</b></td>
            <td>$${Number(ev.observed_price).toFixed(2)}</td>
            <td><span class="status-pill ARMED">${ev.delivery_status}</span></td>
            <td>${new Date(ev.triggered_at).toLocaleString()}</td>
          </tr>`).join('');
      }
    }

    async function createRule() {
      const rule_type = document.getElementById('ruleType').value;
      const body = {
        symbol: document.getElementById('sym').value,
        email: document.getElementById('email').value,
        rule_type,
        threshold_value: Number(document.getElementById('threshold').value),
        cooldown_minutes: Number(document.getElementById('cooldown').value),
      };
      if (rule_type.startsWith('PCT_')) body.window_minutes = Number(document.getElementById('windowMin').value);
      const res = await fetch('/api/v1/rules', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
      const data = await res.json();
      if (!res.ok) { showMsg('createMsg', JSON.stringify(data.detail), false); return; }
      showMsg('createMsg', `Created ${data.symbol} ${data.rule_type} rule.`, true);
      refreshAll();
    }

    async function toggleRule(id, nextStatus) {
      await fetch(`/api/v1/rules/${id}`, { method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({status: nextStatus}) });
      refreshAll();
    }

    async function deleteRule(id) {
      await fetch(`/api/v1/rules/${id}`, { method:'DELETE' });
      refreshAll();
    }

    async function evaluateNow() {
      const sym = document.getElementById('ovSym').value.trim().toUpperCase();
      const price = document.getElementById('ovPrice').value;
      const payload = (sym && price) ? { price_overrides: { [sym]: Number(price) } } : {};
      const res = await fetch('/api/v1/dev/evaluate-now', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload) });
      const data = await res.json();
      if (!res.ok) { showMsg('evalMsg', JSON.stringify(data.detail), false); return; }
      showMsg('evalMsg', `Checked ${data.symbols_checked} symbol(s), evaluated ${data.rules_evaluated} rule(s), triggered ${data.alerts_triggered} alert(s).`, true);
      refreshAll();
    }

    refreshAll();
  </script>
</body>
</html>
"""


@app.get("/", include_in_schema=False)
def root(request: Request) -> Response:
    """Serve interactive dashboard to browsers, or service metadata JSON to API clients."""
    accept = request.headers.get("accept", "")
    if "text/html" in accept:
        return HTMLResponse(content=DASHBOARD_HTML)
    return JSONResponse(
        content={
            "service": settings.app_name,
            "version": settings.app_version,
            "health": "/health",
            "docs": "/docs",
        }
    )


app.include_router(health_router)
app.include_router(api_router)
