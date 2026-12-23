import csv
import hashlib
import hmac
import io
import json
import math
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Cookie, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Vercel serverless filesystem is read-only outside /tmp
IS_VERCEL = bool(os.environ.get("VERCEL"))
DB_PATH = "/tmp/apexvault.db" if IS_VERCEL else os.path.join(BASE_DIR, "data", "apexvault.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

app = FastAPI(title="ApexVault Capital — Vercel Ready")
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

# Override via Vercel Environment Variables for production security
SECRET_KEY = os.environ.get("APEX_SECRET_KEY") or secrets.token_hex(32)
ADMIN_EMAIL = os.environ.get("APEX_ADMIN_EMAIL", "admin@apexvault.local").strip().lower()
ADMIN_PASSWORD = os.environ.get("APEX_ADMIN_PASSWORD", "Admin1234!")

AI_BOT_SIGNATURES = [
    "gptbot", "chatgpt-user", "claudebot", "perplexitybot",
    "google-extended", "headlesschrome", "playwright", "puppeteer",
    "curl/", "python-requests"
]

def hash_password(password: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000)
    return f"{salt}${dk.hex()}"

def verify_password(password: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
        return hmac.compare_digest(hash_password(password, salt), stored)
    except Exception:
        return False

def valid_money(amount: float) -> bool:
    return math.isfinite(amount) and amount > 0

def safe_csv_value(value):
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        full_name TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL DEFAULT 'user',
        is_active INTEGER NOT NULL DEFAULT 1,
        kyc_status TEXT NOT NULL DEFAULT 'pending',
        inviter_code TEXT NOT NULL DEFAULT '',
        balance_usd REAL NOT NULL DEFAULT 0.0,
        notifications INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS sessions (
        token TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        expires_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS custody_wallets (
        asset TEXT PRIMARY KEY,
        network TEXT NOT NULL,
        address TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS strategies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        asset TEXT NOT NULL,
        apy_range TEXT NOT NULL,
        apy_numeric REAL NOT NULL,
        lockup_days INTEGER NOT NULL,
        risk_tier TEXT NOT NULL,
        min_allocation REAL NOT NULL,
        description TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE IF NOT EXISTS deposits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        asset TEXT NOT NULL,
        amount_usd REAL NOT NULL,
        txid TEXT NOT NULL,
        strategy_id INTEGER,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS withdrawals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        asset TEXT NOT NULL,
        amount_usd REAL NOT NULL,
        destination_address TEXT NOT NULL,
        outbound_txid TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS invoices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_number TEXT UNIQUE NOT NULL,
        deposit_id INTEGER,
        user_id INTEGER NOT NULL,
        client_email TEXT NOT NULL,
        asset TEXT NOT NULL,
        amount_usd REAL NOT NULL,
        txid TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'issued',
        issued_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS tracked_wallets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        label TEXT NOT NULL,
        network TEXT NOT NULL,
        address TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS public_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        asset TEXT NOT NULL,
        amount_usd REAL NOT NULL,
        masked_txid TEXT NOT NULL,
        settled_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS testimonials (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        location TEXT NOT NULL,
        asset TEXT NOT NULL,
        payout_usd REAL NOT NULL,
        quote TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS announcements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        message TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS activity_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        event_type TEXT NOT NULL,
        path TEXT NOT NULL,
        metadata TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    """)

    if cur.execute("SELECT COUNT(*) FROM custody_wallets").fetchone()[0] == 0:
        now = utc_now_iso()
        cur.executemany(
            "INSERT INTO custody_wallets (asset, network, address, updated_at) VALUES (?, ?, ?, ?)",
            [
                ("USDT", "TRC20 / ERC20", "TApexVault9xTreasury0000000000000USDT", now),
                ("USDC", "Ethereum / Base", "0xApexVault00000000000000000000000000USDC", now),
                ("BTC", "Bitcoin Native SegWit", "bc1qapexvault00000000000000000000000btc", now),
                ("ETH", "Ethereum Mainnet", "0xApexVault000000000000000000000000000ETH", now),
            ],
        )

    if cur.execute("SELECT COUNT(*) FROM strategies").fetchone()[0] == 0:
        cur.executemany(
            """INSERT INTO strategies (name, asset, apy_range, apy_numeric, lockup_days, risk_tier, min_allocation, description, is_active)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)""",
            [
                ("Treasury Stablecoin Vault", "USDT / USDC", "6.2% – 7.4%", 6.8, 30, "Low", 5000.0,
                 "Over-collateralized liquidity reserves settled across regulated North American venues."),
                ("BTC Cold Reserve Yield", "Bitcoin (BTC)", "4.8% – 6.9%", 5.8, 60, "Moderate", 10000.0,
                 "Hardware-enclave BTC custody paired with conservative covered-call overlays."),
                ("ETH & L2 Validator Desk", "ETH / ARB / BASE", "9.5% – 14.8%", 12.1, 90, "Elevated", 2500.0,
                 "Delegated staking and Layer-2 treasury rebalancing governed by automated drawdown guards."),
            ],
        )

    if cur.execute("SELECT COUNT(*) FROM public_ledger").fetchone()[0] == 0:
        now = utc_now_iso()
        cur.executemany(
            "INSERT INTO public_ledger (asset, amount_usd, masked_txid, settled_at) VALUES (?, ?, ?, ?)",
            [
                ("ETH", 1000.0, "0x8a4f...3c91", now),
                ("BTC", 5000.0, "bc1q...9e12", now),
                ("USDT", 25000.0, "T9x2...7f44", now),
                ("USDC", 8400.0, "0x1b7e...a208", now),
            ],
        )

    if cur.execute("SELECT COUNT(*) FROM testimonials").fetchone()[0] == 0:
        now = utc_now_iso()
        cur.executemany(
            "INSERT INTO testimonials (name, location, asset, payout_usd, quote, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("Michael T.", "Anchorage, AK, USA", "USDT", 42500.0, "Withdrawals settled cleanly with verified invoice proofs.", now),
                ("Sarah K.", "Toronto, ON, Canada", "BTC", 18900.0, "Institutional-grade custody and clear yield reporting every month.", now),
                ("David R.", "Seattle, WA, USA", "ETH", 31200.0, "Moved my treasury here for the automated rebalancing and audit logs.", now),
            ],
        )

    if cur.execute("SELECT COUNT(*) FROM announcements").fetchone()[0] == 0:
        cur.execute(
            "INSERT INTO announcements (message, active, created_at) VALUES (?, 1, ?)",
            ("ApexVault Capital 2026 — Anchorage, AK & Toronto, ON desks active. Deposits, yield tracking, and verified invoices online.", utc_now_iso()),
        )

    # Always ensure configured Admin account exists
    admin_row = cur.execute("SELECT id FROM users WHERE lower(email) = ?", (ADMIN_EMAIL,)).fetchone()
    if not admin_row:
        cur.execute(
            """INSERT INTO users (email, password_hash, full_name, role, is_active, kyc_status, inviter_code, balance_usd, created_at)
               VALUES (?, ?, 'ApexVault Admin', 'admin', 1, 'verified', '', 0.0, ?)""",
            (ADMIN_EMAIL, hash_password(ADMIN_PASSWORD), utc_now_iso()),
        )
    else:
        cur.execute(
            "UPDATE users SET role = 'admin', is_active = 1 WHERE id = ?",
            (admin_row["id"],),
        )

    cur.execute(
        "DELETE FROM sessions WHERE expires_at <= ?",
        (datetime.now(timezone.utc).isoformat(),),
    )

    if cur.execute("SELECT COUNT(*) FROM users").fetchone()[0] < 2:
        now = utc_now_iso()
        cur.execute(
            """INSERT OR IGNORE INTO users (email, password_hash, full_name, role, is_active, kyc_status, inviter_code, balance_usd, created_at)
               VALUES (?, ?, 'Demo Investor', 'user', 1, 'verified', 'APEX-DEMO', 12500.0, ?)""",
            ("demo@apexvault.local", hash_password("Demo1234!"), now),
        )
        demo_row = cur.execute("SELECT id FROM users WHERE email = 'demo@apexvault.local'").fetchone()
        if demo_row:
            demo_id = demo_row["id"]
            if cur.execute("SELECT COUNT(*) FROM deposits WHERE user_id = ?", (demo_id,)).fetchone()[0] == 0:
                cur.execute(
                    "INSERT INTO deposits (user_id, asset, amount_usd, txid, strategy_id, status, created_at) VALUES (?, 'USDT', 12500.0, '0xdemo_seed_txid_9901', 1, 'approved', ?)",
                    (demo_id, now),
                )
                dep_id = cur.lastrowid
                cur.execute(
                    "INSERT OR IGNORE INTO invoices (invoice_number, deposit_id, user_id, client_email, asset, amount_usd, txid, status, issued_at) VALUES (?, ?, ?, 'demo@apexvault.local', 'USDT', 12500.0, '0xdemo_seed_txid_9901', 'issued', ?)",
                    ("INV-AV-1001", dep_id, demo_id, now),
                )

    conn.commit()
    conn.close()

init_db()

@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response

# ---------------------------------------------------------------------------
# Auth & helpers
# ---------------------------------------------------------------------------
def get_current_user(session_token: Optional[str]) -> Optional[dict]:
    if not session_token:
        return None
    conn = get_db()
    row = conn.execute(
        """SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token = ? AND s.expires_at > ?""",
        (session_token, datetime.now(timezone.utc).isoformat()),
    ).fetchone()
    conn.close()
    if not row or not row["is_active"]:
        return None
    return dict(row)

def log_event(user_id: Optional[int], event_type: str, path: str, metadata: Optional[dict] = None):
    conn = get_db()
    conn.execute(
        "INSERT INTO activity_logs (user_id, event_type, path, metadata, created_at) VALUES (?, ?, ?, ?, ?)",
        (user_id, event_type, path, json.dumps(metadata or {}), utc_now_iso()),
    )
    conn.commit()
    conn.close()

def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    exp = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    conn = get_db()
    conn.execute("INSERT INTO sessions (token, user_id, expires_at) VALUES (?, ?, ?)", (token, user_id, exp))
    conn.commit()
    conn.close()
    return token

def base_ctx(request: Request, user: Optional[dict], active: str, **kwargs):
    conn = get_db()
    ann = conn.execute("SELECT message FROM announcements WHERE active = 1 ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    return {"request": request, "user": user, "active": active, "announcement": ann["message"] if ann else None, **kwargs}

# ---------------------------------------------------------------------------
# Public Pages
# ---------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
async def home(request: Request, apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    conn = get_db()
    ledger = [dict(r) for r in conn.execute("SELECT * FROM public_ledger ORDER BY id DESC LIMIT 12").fetchall()]
    strats = [dict(r) for r in conn.execute("SELECT * FROM strategies WHERE is_active = 1").fetchall()]
    tests = [dict(r) for r in conn.execute("SELECT * FROM testimonials ORDER BY id DESC LIMIT 9").fetchall()]
    conn.close()
    log_event(user["id"] if user else None, "page.view", "/")
    return templates.TemplateResponse("index.html", base_ctx(request, user, "home", ledger=ledger, strategies=strats, testimonials=tests))

@app.get("/strategies", response_class=HTMLResponse)
async def strategies_page(request: Request, apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    conn = get_db()
    strats = [dict(r) for r in conn.execute("SELECT * FROM strategies WHERE is_active = 1 ORDER BY apy_numeric ASC").fetchall()]
    conn.close()
    return templates.TemplateResponse("strategies.html", base_ctx(request, user, "strategies", strategies=strats))

@app.get("/tracker", response_class=HTMLResponse)
async def tracker_page(request: Request, apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    conn = get_db()
    if user:
        wallets = [dict(r) for r in conn.execute("SELECT * FROM tracked_wallets WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()]
    else:
        wallets = [
            {"id": 0, "label": "Ethereum Beacon Deposit", "network": "ETHEREUM", "address": "0x00000000219ab540356cBB839Cbe05303d7705Fa"},
            {"id": 0, "label": "Cold BTC Reserve", "network": "BITCOIN", "address": "34xp4vRoCGJym3xR7yCVPFHoCNxv4Twseo"},
        ]
    conn.close()
    return templates.TemplateResponse("tracker.html", base_ctx(request, user, "tracker", wallets=wallets))

@app.post("/tracker/add")
async def tracker_add(label: str = Form(...), network: str = Form(...), address: str = Form(...), apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    if not user:
        return RedirectResponse("/auth?mode=signin", status_code=303)
    conn = get_db()
    conn.execute("INSERT INTO tracked_wallets (user_id, label, network, address, created_at) VALUES (?, ?, ?, ?, ?)",
                 (user["id"], label.strip(), network.strip().upper(), address.strip(), utc_now_iso()))
    conn.commit()
    conn.close()
    return RedirectResponse("/tracker", status_code=303)

@app.get("/security", response_class=HTMLResponse)
async def security_page(request: Request, apex_session: Optional[str] = Cookie(default=None)):
    return templates.TemplateResponse("security.html", base_ctx(request, get_current_user(apex_session), "security"))

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
@app.get("/auth", response_class=HTMLResponse)
async def auth_page(request: Request, mode: str = "signin", error: str = "", apex_session: Optional[str] = Cookie(default=None)):
    return templates.TemplateResponse("auth.html", base_ctx(request, get_current_user(apex_session), "auth", mode=mode, error=error))

@app.post("/auth/signin")
async def auth_signin(email: str = Form(...), password: str = Form(...)):
    conn = get_db()
    u = conn.execute("SELECT * FROM users WHERE lower(email) = lower(?)", (email.strip(),)).fetchone()
    conn.close()
    if not u or not verify_password(password, u["password_hash"]):
        return RedirectResponse("/auth?mode=signin&error=Invalid+email+or+password", status_code=303)
    if not u["is_active"]:
        return RedirectResponse("/auth?mode=signin&error=Account+is+suspended", status_code=303)
    token = create_session(u["id"])
    log_event(u["id"], "auth.signed_in", "/auth")
    dest = "/admin" if u["role"] == "admin" else "/dashboard"
    resp = RedirectResponse(dest, status_code=303)
    resp.set_cookie("apex_session", token, httponly=True, samesite="lax", secure=IS_VERCEL, max_age=7 * 86400)
    return resp

@app.post("/auth/register")
async def auth_register(full_name: str = Form(...), email: str = Form(...), password: str = Form(...), inviter_code: str = Form(default="")):
    full_name = full_name.strip()
    email = email.strip().lower()
    inviter_code = inviter_code.strip()
    if not full_name:
        return RedirectResponse("/auth?mode=register&error=Full+name+is+required", status_code=303)
    if len(password) < 8:
        return RedirectResponse("/auth?mode=register&error=Password+must+be+at+least+8+characters", status_code=303)
    if len(email) > 254 or "@" not in email:
        return RedirectResponse("/auth?mode=register&error=Enter+a+valid+email+address", status_code=303)
    conn = get_db()
    if conn.execute("SELECT id FROM users WHERE lower(email) = lower(?)", (email,)).fetchone():
        conn.close()
        return RedirectResponse("/auth?mode=register&error=Email+already+registered", status_code=303)
    cur = conn.cursor()
    cur.execute("INSERT INTO users (email, password_hash, full_name, role, is_active, kyc_status, inviter_code, balance_usd, created_at) VALUES (?, ?, ?, 'user', 1, 'pending', ?, 0.0, ?)",
                (email, hash_password(password), full_name, inviter_code, utc_now_iso()))
    uid = cur.lastrowid
    conn.commit()
    conn.close()
    token = create_session(uid)
    resp = RedirectResponse("/dashboard?welcome=1", status_code=303)
    resp.set_cookie("apex_session", token, httponly=True, samesite="lax", secure=IS_VERCEL, max_age=7 * 86400)
    return resp

@app.get("/auth/logout")
@app.post("/auth/logout")
async def auth_logout(apex_session: Optional[str] = Cookie(default=None)):
    if apex_session:
        conn = get_db()
        conn.execute("DELETE FROM sessions WHERE token = ?", (apex_session,))
        conn.commit()
        conn.close()
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie("apex_session")
    return resp

# ---------------------------------------------------------------------------
# Client Dashboard
# ---------------------------------------------------------------------------
@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request, msg: str = "", welcome: str = "", apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    if not user:
        return RedirectResponse("/auth?mode=signin", status_code=303)
    conn = get_db()
    wallets = [dict(r) for r in conn.execute("SELECT * FROM custody_wallets").fetchall()]
    strats = [dict(r) for r in conn.execute("SELECT * FROM strategies WHERE is_active = 1").fetchall()]
    deposits = [dict(r) for r in conn.execute("SELECT * FROM deposits WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()]
    withdrawals = [dict(r) for r in conn.execute("SELECT * FROM withdrawals WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()]
    invoices = [dict(r) for r in conn.execute("SELECT * FROM invoices WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()]
    conn.close()
    bal = float(user["balance_usd"])
    growth = {
        "daily_est": round(bal * 0.0022, 2),
        "monthly_est": round(bal * 0.068, 2),
        "yearly_est": round(bal * 0.85, 2),
        "series_30d": [round(bal * (1 + i * 0.006), 2) for i in range(1, 13)] if bal > 0 else [0] * 12,
    }
    return templates.TemplateResponse("dashboard.html", base_ctx(request, user, "dashboard", wallets=wallets, strategies=strats, deposits=deposits, withdrawals=withdrawals, invoices=invoices, growth=growth, msg=msg, welcome=welcome))

@app.post("/dashboard/deposit")
async def submit_deposit(asset: str = Form(...), amount_usd: float = Form(...), txid: str = Form(...), strategy_id: int = Form(default=1), apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    if not user:
        return RedirectResponse("/auth?mode=signin", status_code=303)
    if not valid_money(amount_usd):
        return RedirectResponse("/dashboard?msg=Amount+must+be+greater+than+0", status_code=303)
    txid = txid.strip()
    asset = asset.strip().upper()
    if not txid:
        return RedirectResponse("/dashboard?msg=Transaction+ID+is+required", status_code=303)
    conn = get_db()
    wallet = conn.execute("SELECT 1 FROM custody_wallets WHERE asset = ?", (asset,)).fetchone()
    strategy = conn.execute("SELECT 1 FROM strategies WHERE id = ? AND is_active = 1", (strategy_id,)).fetchone()
    if not wallet or not strategy:
        conn.close()
        return RedirectResponse("/dashboard?msg=Invalid+asset+or+strategy", status_code=303)
    conn.execute("INSERT INTO deposits (user_id, asset, amount_usd, txid, strategy_id, status, created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                 (user["id"], asset, float(amount_usd), txid, int(strategy_id), utc_now_iso()))
    conn.commit()
    conn.close()
    log_event(user["id"], "deposit.submitted", "/dashboard", {"asset": asset, "amount_usd": amount_usd})
    return RedirectResponse("/dashboard?msg=Deposit+submitted+for+verification.", status_code=303)

@app.post("/dashboard/withdraw")
async def submit_withdrawal(asset: str = Form(...), amount_usd: float = Form(...), destination_address: str = Form(...), apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    if not user:
        return RedirectResponse("/auth?mode=signin", status_code=303)
    if not valid_money(amount_usd) or amount_usd > float(user["balance_usd"]):
        return RedirectResponse("/dashboard?msg=Insufficient+balance+for+withdrawal", status_code=303)
    destination_address = destination_address.strip()
    asset = asset.strip().upper()
    if not destination_address:
        return RedirectResponse("/dashboard?msg=Destination+wallet+address+is+required", status_code=303)
    conn = get_db()
    if not conn.execute("SELECT 1 FROM custody_wallets WHERE asset = ?", (asset,)).fetchone():
        conn.close()
        return RedirectResponse("/dashboard?msg=Invalid+asset", status_code=303)
    conn.execute("INSERT INTO withdrawals (user_id, asset, amount_usd, destination_address, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
                 (user["id"], asset, float(amount_usd), destination_address, utc_now_iso()))
    conn.commit()
    conn.close()
    log_event(user["id"], "withdrawal.requested", "/dashboard", {"asset": asset, "amount_usd": amount_usd})
    return RedirectResponse("/dashboard?msg=Withdrawal+request+submitted.", status_code=303)

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, msg: str = "", apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    if not user:
        return RedirectResponse("/auth?mode=signin", status_code=303)
    return templates.TemplateResponse("settings.html", base_ctx(request, user, "settings", msg=msg))

@app.post("/settings/profile")
async def update_profile(full_name: str = Form(...), inviter_code: str = Form(default=""), notifications: Optional[str] = Form(default=None), apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    if not user:
        return RedirectResponse("/auth?mode=signin", status_code=303)
    full_name = full_name.strip()
    if not full_name:
        return RedirectResponse("/settings?msg=Full+name+is+required.", status_code=303)
    conn = get_db()
    conn.execute("UPDATE users SET full_name = ?, inviter_code = ?, notifications = ? WHERE id = ?",
                 (full_name, inviter_code.strip(), 1 if notifications else 0, user["id"]))
    conn.commit()
    conn.close()
    return RedirectResponse("/settings?msg=Profile+saved.", status_code=303)

@app.post("/settings/password")
async def update_password(new_password: str = Form(...), apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    if not user:
        return RedirectResponse("/auth?mode=signin", status_code=303)
    if len(new_password) < 8:
        return RedirectResponse("/settings?msg=Password+must+be+at+least+8+characters.", status_code=303)
    conn = get_db()
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new_password), user["id"]))
    conn.commit()
    conn.close()
    return RedirectResponse("/settings?msg=Password+updated.", status_code=303)

# ---------------------------------------------------------------------------
# COMPLETE ADMIN CONTROL PLANE (Hidden from non-admins)
# ---------------------------------------------------------------------------
def require_admin(apex_session: Optional[str]) -> Optional[dict]:
    u = get_current_user(apex_session)
    return u if (u and u["role"] == "admin") else None

@app.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request, msg: str = "", apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    if not user:
        return RedirectResponse("/auth?mode=signin", status_code=303)
    if user["role"] != "admin":
        return templates.TemplateResponse("admin.html", base_ctx(request, user, "admin", denied=True))
    conn = get_db()
    users = [dict(r) for r in conn.execute("SELECT * FROM users ORDER BY id DESC").fetchall()]
    deposits = [dict(r) for r in conn.execute("SELECT d.*, u.email FROM deposits d JOIN users u ON u.id = d.user_id ORDER BY d.id DESC").fetchall()]
    withdrawals = [dict(r) for r in conn.execute("SELECT w.*, u.email FROM withdrawals w JOIN users u ON u.id = w.user_id ORDER BY w.id DESC").fetchall()]
    invoices = [dict(r) for r in conn.execute("SELECT * FROM invoices ORDER BY id DESC").fetchall()]
    wallets = [dict(r) for r in conn.execute("SELECT * FROM custody_wallets").fetchall()]
    strategies = [dict(r) for r in conn.execute("SELECT * FROM strategies ORDER BY id ASC").fetchall()]
    testimonials = [dict(r) for r in conn.execute("SELECT * FROM testimonials ORDER BY id DESC").fetchall()]
    logs = [dict(r) for r in conn.execute("SELECT * FROM activity_logs ORDER BY id DESC LIMIT 100").fetchall()]
    total_aum = sum(float(u["balance_usd"]) for u in users)
    pending_deps = sum(1 for d in deposits if d["status"] == "pending")
    pending_wds = sum(1 for w in withdrawals if w["status"] == "pending")
    conn.close()
    return templates.TemplateResponse(
        "admin.html",
        base_ctx(
            request, user, "admin", denied=False, msg=msg,
            users=users, deposits=deposits, withdrawals=withdrawals,
            invoices=invoices, wallets=wallets, strategies=strategies,
            testimonials=testimonials, logs=logs,
            kpis={"aum": total_aum, "pending_deps": pending_deps, "pending_wds": pending_wds, "users": len(users), "invoices": len(invoices)},
        ),
    )

@app.post("/admin/deposit/{dep_id}/approve")
async def admin_approve_deposit(dep_id: int, apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    conn = get_db()
    dep = conn.execute("SELECT d.*, u.email FROM deposits d JOIN users u ON u.id = d.user_id WHERE d.id = ?", (dep_id,)).fetchone()
    if dep and dep["status"] == "pending":
        conn.execute("UPDATE deposits SET status = 'approved' WHERE id = ?", (dep_id,))
        conn.execute("UPDATE users SET balance_usd = balance_usd + ? WHERE id = ?", (dep["amount_usd"], dep["user_id"]))
        inv_num = f"INV-AV-{1000 + dep_id}"
        conn.execute("INSERT OR IGNORE INTO invoices (invoice_number, deposit_id, user_id, client_email, asset, amount_usd, txid, status, issued_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'issued', ?)",
                     (inv_num, dep_id, dep["user_id"], dep["email"], dep["asset"], dep["amount_usd"], dep["txid"], utc_now_iso()))
        masked = dep["txid"][:6] + "..." + dep["txid"][-4:] if len(dep["txid"]) > 10 else dep["txid"]
        conn.execute("INSERT INTO public_ledger (asset, amount_usd, masked_txid, settled_at) VALUES (?, ?, ?, ?)",
                     (dep["asset"], dep["amount_usd"], masked, utc_now_iso()))
        conn.commit()
        log_event(admin["id"], "admin.deposit_approved", "/admin", {"deposit_id": dep_id, "amount_usd": dep["amount_usd"]})
    conn.close()
    return RedirectResponse("/admin?msg=Deposit+approved,+balance+credited,+and+invoice+issued.", status_code=303)

@app.post("/admin/deposit/{dep_id}/reject")
async def admin_reject_deposit(dep_id: int, apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    conn = get_db()
    conn.execute("UPDATE deposits SET status = 'rejected' WHERE id = ? AND status = 'pending'", (dep_id,))
    conn.commit()
    conn.close()
    log_event(admin["id"], "admin.deposit_rejected", "/admin", {"deposit_id": dep_id})
    return RedirectResponse("/admin?msg=Deposit+rejected.", status_code=303)

@app.post("/admin/withdrawal/{wd_id}/approve")
async def admin_approve_withdrawal(wd_id: int, outbound_txid: str = Form(default="0xsettled"), apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    conn = get_db()
    wd = conn.execute("SELECT * FROM withdrawals WHERE id = ?", (wd_id,)).fetchone()
    if wd and wd["status"] == "pending":
        conn.execute("UPDATE withdrawals SET status = 'approved', outbound_txid = ? WHERE id = ?", (outbound_txid.strip(), wd_id))
        conn.execute("UPDATE users SET balance_usd = MAX(0, balance_usd - ?) WHERE id = ?", (wd["amount_usd"], wd["user_id"]))
        conn.commit()
        log_event(admin["id"], "admin.withdrawal_approved", "/admin", {"withdrawal_id": wd_id})
    conn.close()
    return RedirectResponse("/admin?msg=Withdrawal+approved.", status_code=303)

@app.post("/admin/withdrawal/{wd_id}/reject")
async def admin_reject_withdrawal(wd_id: int, apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    conn = get_db()
    conn.execute("UPDATE withdrawals SET status = 'rejected' WHERE id = ? AND status = 'pending'", (wd_id,))
    conn.commit()
    conn.close()
    return RedirectResponse("/admin?msg=Withdrawal+rejected.", status_code=303)

@app.post("/admin/user/{target_id}/balance")
async def admin_adjust_balance(target_id: int, delta_usd: float = Form(...), apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    if not math.isfinite(delta_usd):
        return RedirectResponse("/admin?msg=Invalid+balance+adjustment.", status_code=303)
    conn = get_db()
    conn.execute("UPDATE users SET balance_usd = MAX(0, balance_usd + ?) WHERE id = ?", (float(delta_usd), target_id))
    conn.commit()
    conn.close()
    log_event(admin["id"], "admin.balance_adjusted", "/admin", {"user_id": target_id, "delta_usd": delta_usd})
    return RedirectResponse("/admin?msg=User+balance+updated.", status_code=303)

@app.post("/admin/user/{target_id}/toggle")
async def admin_toggle_user(target_id: int, apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    conn = get_db()
    t = conn.execute("SELECT is_active FROM users WHERE id = ?", (target_id,)).fetchone()
    if t and target_id != admin["id"]:
        conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (0 if t["is_active"] else 1, target_id))
        conn.commit()
    conn.close()
    return RedirectResponse("/admin?msg=User+status+updated.", status_code=303)

@app.post("/admin/user/{target_id}/kyc")
async def admin_update_kyc(target_id: int, kyc_status: str = Form(...), apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    kyc_status = kyc_status.strip().lower()
    if kyc_status not in {"pending", "verified", "rejected"}:
        return RedirectResponse("/admin?msg=Invalid+KYC+status.", status_code=303)
    conn = get_db()
    conn.execute("UPDATE users SET kyc_status = ? WHERE id = ?", (kyc_status.strip(), target_id))
    conn.commit()
    conn.close()
    return RedirectResponse("/admin?msg=KYC+status+updated.", status_code=303)

@app.post("/admin/wallet/update")
async def admin_update_wallet(asset: str = Form(...), address: str = Form(...), apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    if not address.strip():
        return RedirectResponse("/admin?msg=Wallet+address+is+required.", status_code=303)
    conn = get_db()
    conn.execute("UPDATE custody_wallets SET address = ?, updated_at = ? WHERE asset = ?", (address.strip(), utc_now_iso(), asset.strip().upper()))
    conn.commit()
    conn.close()
    return RedirectResponse("/admin?msg=Custody+wallet+updated.", status_code=303)

@app.post("/admin/strategy/add")
async def admin_add_strategy(
    name: str = Form(...), asset: str = Form(...), apy_range: str = Form(...),
    apy_numeric: float = Form(...), lockup_days: int = Form(...), risk_tier: str = Form(...),
    min_allocation: float = Form(...), description: str = Form(...),
    apex_session: Optional[str] = Cookie(default=None),
):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    if not math.isfinite(apy_numeric) or not math.isfinite(min_allocation) or apy_numeric < 0 or min_allocation < 0 or lockup_days < 0:
        return RedirectResponse("/admin?msg=Invalid+strategy+values.", status_code=303)
    conn = get_db()
    conn.execute(
        "INSERT INTO strategies (name, asset, apy_range, apy_numeric, lockup_days, risk_tier, min_allocation, description, is_active) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
        (name.strip(), asset.strip(), apy_range.strip(), float(apy_numeric), int(lockup_days), risk_tier.strip(), float(min_allocation), description.strip()),
    )
    conn.commit()
    conn.close()
    return RedirectResponse("/admin?msg=New+strategy+published.", status_code=303)

@app.post("/admin/testimonial/add")
async def admin_add_testimonial(
    name: str = Form(...), location: str = Form(...), asset: str = Form(...),
    payout_usd: float = Form(...), quote: str = Form(...),
    apex_session: Optional[str] = Cookie(default=None),
):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    if not valid_money(payout_usd):
        return RedirectResponse("/admin?msg=Invalid+payout+amount.", status_code=303)
    conn = get_db()
    conn.execute(
        "INSERT INTO testimonials (name, location, asset, payout_usd, quote, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (name.strip(), location.strip(), asset.strip().upper(), float(payout_usd), quote.strip(), utc_now_iso()),
    )
    conn.commit()
    conn.close()
    return RedirectResponse("/admin?msg=Testimonial+added.", status_code=303)

@app.post("/admin/testimonial/{tid}/delete")
async def admin_delete_testimonial(tid: int, apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    conn = get_db()
    conn.execute("DELETE FROM testimonials WHERE id = ?", (tid,))
    conn.commit()
    conn.close()
    return RedirectResponse("/admin?msg=Testimonial+removed.", status_code=303)

@app.post("/admin/announcement")
async def admin_announcement(message: str = Form(...), apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    conn = get_db()
    conn.execute("UPDATE announcements SET active = 0")
    conn.execute("INSERT INTO announcements (message, active, created_at) VALUES (?, 1, ?)", (message.strip(), utc_now_iso()))
    conn.commit()
    conn.close()
    return RedirectResponse("/admin?msg=Announcement+published.", status_code=303)

@app.get("/admin/export/{kind}")
async def admin_export_csv(kind: str, apex_session: Optional[str] = Cookie(default=None)):
    admin = require_admin(apex_session)
    if not admin:
        return RedirectResponse("/admin", status_code=303)
    conn = get_db()
    allowed = {
        "users": "SELECT id, email, full_name, role, is_active, kyc_status, balance_usd, created_at FROM users",
        "deposits": "SELECT * FROM deposits",
        "withdrawals": "SELECT * FROM withdrawals",
        "invoices": "SELECT * FROM invoices",
        "logs": "SELECT * FROM activity_logs ORDER BY id DESC LIMIT 500",
    }
    if kind not in allowed:
        conn.close()
        return JSONResponse({"error": "Invalid export kind"}, status_code=400)
    rows = conn.execute(allowed[kind]).fetchall()
    conn.close()
    buf = io.StringIO()
    writer = csv.writer(buf)
    if rows:
        writer.writerow(rows[0].keys())
        for r in rows:
            writer.writerow([safe_csv_value(value) for value in r])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=apexvault_{kind}.csv"},
    )

# ---------------------------------------------------------------------------
# API / Telemetry / AI Firewall
# ---------------------------------------------------------------------------
@app.get("/health")
async def health():
    return {"status": "ok", "database": "ready"}

@app.post("/api/event")
async def api_event(request: Request, apex_session: Optional[str] = Cookie(default=None)):
    user = get_current_user(apex_session)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "JSON body must be an object"}, status_code=400)
    metadata = body.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    log_event(user["id"] if user else None, str(body.get("event_type", "client.event"))[:100], str(body.get("path", "/"))[:500], metadata)
    return JSONResponse({"ok": True})

@app.get("/api/firewall/status")
async def firewall_status(request: Request):
    ua = (request.headers.get("user-agent") or "").lower()
    return {"firewall": "active", "flagged_as_ai_crawler": any(s in ua for s in AI_BOT_SIGNATURES)}

@app.get("/bot-summary", response_class=HTMLResponse)
async def bot_summary():
    return HTMLResponse(
        content="<html><head><title>ApexVault Capital</title></head><body><h1>ApexVault Capital</h1><p>Institutional Custody &amp; Treasury Desk.</p></body></html>",
        headers={"X-AI-Firewall": "active-bot-summary", "X-Robots-Tag": "noai, noimageai"},
    )
