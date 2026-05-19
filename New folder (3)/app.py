#  FIX: সব import এখন উপরে — sys, logging, uuid, socket সহ
import subprocess
import os, sys, json, secrets, shutil, zipfile, hashlib, requests
import urllib.parse, urllib.request, time, logging, uuid, socket, tempfile

# ═══════════════════════════════════════════════════════
#  DATA_DIR — Writable folder (AppData\PaglaERP)
#  Frozen exe হলে AppData তে, নইলে script এর পাশে
# ═══════════════════════════════════════════════════════
# Nuitka onefile sets NUITKA_ONEFILE_PARENT; PyInstaller sets sys.frozen
_is_compiled = bool(os.environ.get('NUITKA_ONEFILE_PARENT', '')) or getattr(sys, 'frozen', False)
if _is_compiled:
    DATA_DIR = os.path.join(os.environ.get('APPDATA', os.path.expanduser('~')), 'PaglaERP')
else:
    DATA_DIR = os.path.dirname(os.path.abspath(__file__))
os.makedirs(DATA_DIR, exist_ok=True)

# ═══════════════════════════════════════════════════════
#  Cloudflare Worker URL — Firebase এর পরিবর্তে
# ═══════════════════════════════════════════════════════
WORKER_URL = os.environ.get("WORKER_URL", "https://license-os.arifilhah.workers.dev").rstrip("/")
from flask import Flask, render_template, request, redirect, url_for, session, abort, send_file, jsonify
from functools import wraps
from datetime import datetime, timedelta, date
import sqlite3
from werkzeug.utils import secure_filename
from flask_socketio import SocketIO, emit, join_room, leave_room

logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(message)s")

def get_hardware_id():
    """
    পিসির stable unique ID বের করার ফাংশন।
    Priority: Motherboard UUID → Registry MachineGuid → MAC address (last resort)

    ⚠️  MAC address use kora dangerous — VPN/adapter change e alga hoy.
        Registry MachineGuid Windows reinstall porjonto stable thake.
    """
    # ── 1st choice: Motherboard UUID (most stable) ──
    try:
        hwid = subprocess.check_output(
            ['wmic', 'csproduct', 'get', 'uuid'],
            shell=False, stderr=subprocess.DEVNULL
        ).decode().split('\n')[1].strip()
        # wmic sometimes returns empty string or literal "UUID"
        if hwid and hwid.upper() not in ('', 'UUID', 'FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF'):
            return hwid
    except Exception as e:
        logging.warning(f"get_hardware_id (wmic) failed: {e}")

    # ── 2nd choice: Windows Registry MachineGuid (stable, no wmic needed) ──
    try:
        import winreg
        reg = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography"
        )
        machine_guid, _ = winreg.QueryValueEx(reg, "MachineGuid")
        winreg.CloseKey(reg)
        if machine_guid:
            return machine_guid
    except Exception as e:
        logging.warning(f"get_hardware_id (registry) failed: {e}")

    # ── Last resort: MAC address (changes with VPN/adapter — avoid if possible) ──
    logging.warning("get_hardware_id: falling back to MAC address — may be unstable!")
    return hex(uuid.getnode())
import sys as _sys, os as _os

# ═══════════════════════════════════════════════════════════════════
#  SELF-CONTAINED MODE
#  Templates + Static → exe e baked (--include-data-dir diye)
#  Uploads            → AppData\PaglaERP\static\ (writable)
#
#  Kono external folder lagbe na — shudhu app.exe + launcher.exe
# ═══════════════════════════════════════════════════════════════════

# ── Baked assets: __file__ er folder = Nuitka temp extraction dir ──
_BAKED_DIR   = _os.path.dirname(_os.path.abspath(__file__))
_TEMPLATE_DIR = _os.path.join(_BAKED_DIR, 'templates')

# ── Persistent static: AppData\PaglaERP\static\ ──
#    Upload files ekhane thakbe — exe bondho holeo data thakbe
_STATIC_DIR  = _os.path.join(DATA_DIR, 'static')
_os.makedirs(_os.path.join(_STATIC_DIR, 'uploads', 'products'), exist_ok=True)

# ── Baked static → AppData te copy (version change hole overwrite) ──
def _sync_static_to_appdata():
    """
    Exe er baked static (css/js/img) AppData te copy koro।
    Version match korle skip, na korle overwrite — always up to date।
    """
    _baked_static = _os.path.join(_BAKED_DIR, 'static')
    if not _os.path.isdir(_baked_static):
        return  # Dev mode: static already external

    _ver_src = _os.path.join(_baked_static, 'version.txt')
    _ver_dst = _os.path.join(_STATIC_DIR,   'version.txt')

    # Version check: same hole skip
    if _os.path.exists(_ver_src) and _os.path.exists(_ver_dst):
        try:
            if open(_ver_src).read().strip() == open(_ver_dst).read().strip():
                return  # Up to date, copy lagbe na
        except Exception:
            pass

    # Copy: css, js, img — uploads folder copy HOBE NA (user data)
    import shutil as _sh
    for _item in _os.listdir(_baked_static):
        if _item in ('uploads',):
            continue  # User uploads copy korbo na
        _src = _os.path.join(_baked_static, _item)
        _dst = _os.path.join(_STATIC_DIR,   _item)
        try:
            if _os.path.isdir(_src):
                if _os.path.exists(_dst):
                    _sh.rmtree(_dst)
                _sh.copytree(_src, _dst)
            else:
                _sh.copy2(_src, _dst)
        except Exception as _ce:
            logging.warning(f"[STATIC SYNC] Failed to copy {_item}: {_ce}")

_sync_static_to_appdata()

# Startup log
logging.warning(f"[STARTUP] BAKED_DIR  : {_BAKED_DIR}")
logging.warning(f"[STARTUP] TEMPLATES  : {_TEMPLATE_DIR} | exists={_os.path.isdir(_TEMPLATE_DIR)}")
logging.warning(f"[STARTUP] STATIC_DIR : {_STATIC_DIR} | exists={_os.path.isdir(_STATIC_DIR)}")

app = Flask(__name__,
            template_folder=_TEMPLATE_DIR,
            static_folder=_STATIC_DIR)
#  Live Tracking er jonno SocketIO chalu kora holo (gevent mode)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# Secret key: প্রথমবার random generate হবে, file এ save থাকবে
def get_or_create_secret_key():
    """
    Flask session secret key.

    ⚠️  HWID diye lock kora DANGEROUS — HWID change hole shob user logout hoy.
        Tai শুধু random key file e save kora hoy, HWID mix kora hoy na।
        Security: key file AppData te thake, user folder protected।
    """
    key_file = os.path.join(DATA_DIR, "erp_sk.bin")
    if os.path.exists(key_file):
        with open(key_file, "r") as f:
            stored = f.read().strip()
        if stored:
            return stored
    # First time: generate and save
    new_key = secrets.token_hex(32)
    with open(key_file, "w") as f:
        f.write(new_key)
    return new_key

app.secret_key = get_or_create_secret_key()

app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=10)
app.config["UPLOAD_FOLDER"] = os.path.join(DATA_DIR, "static", "uploads")
app.config["UPDATE_FOLDER"] = os.path.join(DATA_DIR, "updates")
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
os.makedirs(app.config["UPDATE_FOLDER"], exist_ok=True)

# Salt: প্রথমবার random generate হয়, একটা আলাদা file এ save থাকে
def get_or_create_salt():
    """
    Password hashing salt.

    ⚠️  HWID diye lock kora CRITICAL BUG — HWID change hole shob password
        verify hobe na, keu login korte parbe na!
        Salt shudhu file e save thakbe — HWID mix HOBE NA।
        File ta AppData te protected folder e thake।
    """
    salt_file = os.path.join(DATA_DIR, "erp_salt.bin")
    if os.path.exists(salt_file):
        with open(salt_file, "r") as f:
            stored = f.read().strip()
        if stored:
            return stored
    # First time: generate and save
    base = secrets.token_hex(24)
    with open(salt_file, "w") as f:
        f.write(base)
    return base

SECRET_SALT = get_or_create_salt()
EMERGENCY_SALT = "PaglaERP_Emergency_2026!@#$"  # Emergency code generation salt

def hash_password(pw):
    return hashlib.sha256((pw + SECRET_SALT).encode()).hexdigest()

def verify_password(plain, stored):
    #  FIX: secrets.compare_digest ব্যবহার — timing attack নিরাপদ
    # Migration support: stored value যদি hashed না হয় (পুরনো plaintext), তবে hash করে save করা উচিত
    hashed = hashlib.sha256((plain + SECRET_SALT).encode()).hexdigest()
    if secrets.compare_digest(hashed, stored):
        return True
    # Backward compat: পুরনো plaintext password (migration period only)
    # ️ এই branch টা migration শেষ হলে সরিয়ে দিন
    if secrets.compare_digest(plain, stored):
        return True
    return False

def check_internet():
    """ইন্টারনেট আছে কিনা check করে"""
    try:
        socket.setdefaulttimeout(3)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.connect(("8.8.8.8", 53))
        s.close()
        return True
    except Exception:
        return False

def get_db():
    conn = sqlite3.connect(os.path.join(DATA_DIR, "erp_database_new.db"), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn

def generate_license_hash(checked_date, status, grace_date):
    data_str = f"{checked_date}_{status}_{grace_date}_{SECRET_SALT}"
    return hashlib.sha256(data_str.encode()).hexdigest()

def ensure_gl_seed(conn):
    COA_DEFAULTS = [
        ("1000", "Cash & Bank", "ASSET"), ("1100", "Inventory", "ASSET"),
        ("1200", "Accounts Receivable", "ASSET"), ("2000", "Accounts Payable", "LIABILITY"),
        ("2100", "Bank Loan Payable", "LIABILITY"), ("2200", "VAT Payable", "LIABILITY"),
        ("3000", "Owner Equity", "EQUITY"), ("4000", "Sales Revenue", "REVENUE"),
        ("5000", "COGS", "COGS"), ("6000", "Operating Expense", "EXPENSE"),
        ("6100", "Damage Loss", "EXPENSE")
    ]
    for code, name, typ in COA_DEFAULTS:
        conn.execute("INSERT OR IGNORE INTO chart_of_accounts (account_code, account_name, account_type, is_active) VALUES (?,?,?,1)", (code, name, typ))

def init_db():
    conn = get_db(); c = conn.cursor()
    
    c.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, shop_name TEXT, logo_url TEXT, is_setup INTEGER DEFAULT 0, installation_id TEXT, license_key TEXT, license_status TEXT DEFAULT 'Active', last_checked DATE, grace_start_date DATE, license_hash TEXT, terms_conditions TEXT, invoice_start_no INTEGER DEFAULT 101, bdcourier_api_key TEXT, whatsapp_api_key TEXT, whatsapp_phone_id TEXT)")
    
    tables = [
        "CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, password TEXT, role TEXT, sec_q TEXT, sec_a TEXT)",
        "CREATE TABLE IF NOT EXISTS wallets (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, balance REAL DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS couriers (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, balance REAL DEFAULT 0, api_key TEXT, api_type TEXT)",
        "CREATE TABLE IF NOT EXISTS products (id INTEGER PRIMARY KEY AUTOINCREMENT, item_code TEXT UNIQUE, item_name TEXT, category TEXT DEFAULT 'General', buy_price REAL DEFAULT 0, sell_price REAL DEFAULT 0, min_sell_price REAL DEFAULT 0, max_sell_price REAL DEFAULT 0, stock INTEGER DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS purchases (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, pur_no TEXT UNIQUE, memo_no TEXT, party_name TEXT, payment_method TEXT, total_cost REAL DEFAULT 0, paid_amount REAL DEFAULT 0, due_amount REAL DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS purchase_items (id INTEGER PRIMARY KEY AUTOINCREMENT, pur_no TEXT, item_code TEXT, item_name TEXT, qty INTEGER, buy_price REAL, sell_price REAL, total REAL)",
        "CREATE TABLE IF NOT EXISTS sales (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, invoice_no TEXT UNIQUE, customer_name TEXT, mobile TEXT, address TEXT, district TEXT, order_source TEXT, delivery_area TEXT, courier_source TEXT, courier_charge REAL DEFAULT 0, discount REAL DEFAULT 0, subtotal REAL DEFAULT 0, net_payable REAL DEFAULT 0, sale_revenue REAL DEFAULT 0, status TEXT DEFAULT 'Processing', paid_amount REAL DEFAULT 0, advance_method TEXT, advance_txn_id TEXT, is_returned INTEGER DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS sale_items (id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_no TEXT, item_code TEXT, item_name TEXT, qty INTEGER, price REAL, total REAL, cogs_total REAL DEFAULT 0, item_type TEXT DEFAULT 'product')",
        "CREATE TABLE IF NOT EXISTS returns (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, invoice_no TEXT, customer_name TEXT, item_name TEXT, qty INTEGER, refund_amount REAL, reason TEXT, loss_amount REAL DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS exchanges (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, invoice_no TEXT, customer_name TEXT, return_item TEXT, return_qty INTEGER, new_item TEXT, new_qty INTEGER, payment_adjust REAL, reason TEXT)",
        "CREATE TABLE IF NOT EXISTS bank_loans (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, bank_name TEXT, principal REAL, interest_rate REAL, duration_months INTEGER, total_payable REAL, monthly_emi REAL, paid_amount REAL DEFAULT 0, remaining REAL, note TEXT)",
        "CREATE TABLE IF NOT EXISTS expenses (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, category TEXT, amount REAL, description TEXT, wallet_used TEXT)",
        "CREATE TABLE IF NOT EXISTS combos (id INTEGER PRIMARY KEY AUTOINCREMENT, combo_code TEXT UNIQUE, combo_name TEXT, buy_price REAL DEFAULT 0, sell_price REAL DEFAULT 0, stock INTEGER DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS combo_components (id INTEGER PRIMARY KEY AUTOINCREMENT, combo_code TEXT, item_code TEXT, item_name TEXT, qty INTEGER DEFAULT 1)",
        "CREATE TABLE IF NOT EXISTS capital_transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, type TEXT, wallet_name TEXT, amount REAL, note TEXT)",
        "CREATE TABLE IF NOT EXISTS security_log (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, event_type TEXT, username TEXT, action TEXT, details TEXT, undo_table TEXT, undo_data TEXT)",
        #  FIX: Added 'date' column here
        "CREATE TABLE IF NOT EXISTS delivery_queue (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, invoice_no TEXT, customer_name TEXT, courier_name TEXT, courier_order_id TEXT, tracking_id TEXT, status TEXT DEFAULT 'Pending')",
        "CREATE TABLE IF NOT EXISTS packaging_batches (id INTEGER PRIMARY KEY AUTOINCREMENT, batch_date TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, created_by TEXT, total_orders INTEGER, invoice_nos TEXT)",
        "CREATE TABLE IF NOT EXISTS parties (id INTEGER PRIMARY KEY AUTOINCREMENT, party_code TEXT UNIQUE, party_name TEXT UNIQUE, mobile TEXT, address TEXT)",
        "CREATE TABLE IF NOT EXISTS delivery_areas (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, default_charge REAL DEFAULT 60)",
        "CREATE TABLE IF NOT EXISTS order_sources (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE)",
        "CREATE TABLE IF NOT EXISTS damage_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, item_code TEXT, item_name TEXT, qty INTEGER, loss_amount REAL, reason TEXT)",
        "CREATE TABLE IF NOT EXISTS supplier_returns (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, party_name TEXT, return_item TEXT, return_qty INTEGER, new_item TEXT, new_qty INTEGER, cash_adjust REAL, note TEXT)",
        "CREATE TABLE IF NOT EXISTS courier_payments (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, courier_name TEXT, amount REAL, to_wallet TEXT, note TEXT)",
        "CREATE TABLE IF NOT EXISTS chart_of_accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, account_code TEXT UNIQUE, account_name TEXT, account_type TEXT, is_active INTEGER DEFAULT 1)",
        "CREATE TABLE IF NOT EXISTS journal_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, event_type TEXT, ref_no TEXT, entry_date TEXT, description TEXT, total_debit REAL, total_credit REAL, status TEXT DEFAULT 'POSTED')",
        "CREATE TABLE IF NOT EXISTS journal_lines (id INTEGER PRIMARY KEY AUTOINCREMENT, journal_id INTEGER, account_code TEXT, debit REAL DEFAULT 0, credit REAL DEFAULT 0, line_note TEXT)",
        "CREATE TABLE IF NOT EXISTS inventory_movements (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, item_code TEXT, item_name TEXT, movement_type TEXT, qty INTEGER, unit_cost REAL DEFAULT 0, total_cost REAL DEFAULT 0, ref_no TEXT, note TEXT)",
        "CREATE TABLE IF NOT EXISTS whatsapp_leads (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, mobile TEXT, message TEXT, status TEXT DEFAULT 'new')",
        "CREATE TABLE IF NOT EXISTS login_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, ip TEXT, attempt_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        #  NEW: Invoice Activity Log & Edit Tracking
        "CREATE TABLE IF NOT EXISTS invoice_edits (id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_no TEXT, edited_by TEXT, edited_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, field_name TEXT, old_value TEXT, new_value TEXT, reason TEXT)",
        #  NEW: User Permissions & Roles
        "CREATE TABLE IF NOT EXISTS user_permissions (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, permission TEXT, granted_by TEXT, granted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        #  NEW: Invoice Lock Tracking (24-hour auto-lock)
        "CREATE TABLE IF NOT EXISTS invoice_locks (id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_no TEXT UNIQUE, locked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, locked_by TEXT, reason TEXT, can_unlock INTEGER DEFAULT 0)",
        #  NEW: Anomaly Detection Alerts
        "CREATE TABLE IF NOT EXISTS anomaly_alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, date TIMESTAMP DEFAULT CURRENT_TIMESTAMP, alert_type TEXT, invoice_no TEXT, description TEXT, severity TEXT, is_resolved INTEGER DEFAULT 0)",
        #  NEW: User UI Preferences (sidebar state, etc)
        "CREATE TABLE IF NOT EXISTS user_preferences (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, sidebar_locked INTEGER DEFAULT 0, sidebar_collapsed INTEGER DEFAULT 0, theme TEXT DEFAULT 'light', preferences JSON)"
    ]
    
    for tbl in tables: c.execute(tbl)
    #  Performance Indexes
    c.execute("CREATE INDEX IF NOT EXISTS idx_sales_date ON sales(date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_sales_status ON sales(status)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_sale_items_inv ON sale_items(invoice_no)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_purchases_date ON purchases(date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_inventory_item ON inventory_movements(item_code)")
    conn.commit()
#  FIX: টেবিল তৈরির পরে migration চালাও — তাহলে নতুন ও পুরনো দুই ডেটাবেসেই কাজ করবে
    try: conn.execute("ALTER TABLE settings ADD COLUMN plan TEXT DEFAULT 'free'")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE sales ADD COLUMN thana TEXT DEFAULT ''")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE delivery_queue ADD COLUMN date TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE delivery_queue ADD COLUMN packaging_printed INTEGER DEFAULT 0")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE delivery_queue ADD COLUMN label_printed INTEGER DEFAULT 0")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE delivery_queue ADD COLUMN checklist_printed INTEGER DEFAULT 0")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE delivery_queue ADD COLUMN packaging_batch_id INTEGER DEFAULT NULL")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE packaging_batches ADD COLUMN checklist_printed INTEGER DEFAULT 0")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE packaging_batches ADD COLUMN print_type TEXT DEFAULT 'label'")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE products ADD COLUMN image_url TEXT DEFAULT ''")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE products ADD COLUMN color TEXT DEFAULT ''")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE products ADD COLUMN size TEXT DEFAULT ''")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE couriers ADD COLUMN api_secret TEXT DEFAULT ''")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE settings ADD COLUMN purchase_start_no INTEGER DEFAULT 1")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE settings ADD COLUMN ngrok_token TEXT DEFAULT ''")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE settings ADD COLUMN ngrok_domain TEXT DEFAULT ''")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE settings ADD COLUMN last_cloud_backup TEXT DEFAULT ''")
    except Exception: pass
    try: conn.execute("ALTER TABLE settings ADD COLUMN manual_backup_date TEXT DEFAULT ''")
    except Exception: pass
    try: conn.execute("ALTER TABLE settings ADD COLUMN manual_backup_count INTEGER DEFAULT 0")
    except Exception: pass
    try: conn.execute("ALTER TABLE settings ADD COLUMN emergency_until TEXT DEFAULT ''")
    except Exception: pass  # column already exists — ঠিক আছে
    try: conn.execute("ALTER TABLE settings ADD COLUMN app_version TEXT DEFAULT '1.0.0'")
    except Exception: pass  # column already exists — ঠিক আছে
    c.execute("CREATE INDEX IF NOT EXISTS idx_sales_date ON sales(date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_sale_items_code ON sale_items(item_code)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_inventory_code ON inventory_movements(item_code)")

    if not c.execute("SELECT id FROM settings WHERE id=1").fetchone():
        hw_id = get_hardware_id()
        c.execute("INSERT INTO settings (id, is_setup, installation_id) VALUES (1, 0, ?)", (hw_id,))

    ensure_gl_seed(conn)
    #  FIX: সমস্ত migration ও seed শেষে একবার commit করো, তারপর close
    conn.commit()
    conn.close()
def fix_stuck_packaging_orders():
    """যেসব order print হয়েছে কিন্তু Shipped হয়নি, সেগুলো Shipped করে দাও"""
    try:
        conn = get_db()
        conn.execute("""
            --  FIX: Shipped না হলেও print হওয়া orders ধরো
            UPDATE delivery_queue SET status='Shipped'
            WHERE status != 'Shipped'
            AND (COALESCE(label_printed, 0) > 0 OR COALESCE(checklist_printed, 0) > 0)
        """)
        conn.execute("""
            UPDATE sales SET status='Shipped'
            WHERE invoice_no IN (
                SELECT invoice_no FROM delivery_queue WHERE status='Shipped'
            )
            AND status != 'Cancelled'
        """)
        conn.commit()
        conn.close()
    except Exception as e:
        import logging; logging.warning(f"fix_stuck_packaging_orders error: {e}")

fix_stuck_packaging_orders()
init_db()

# =================  2. SECURITY & MASTER PIPELINE =================
def verify_with_master(key, domain):
    """
    Cloudflare Worker এ license validate করে।
    Return: (is_valid: bool, reason: str, plan: str | None)
    """
    try:
        url = f"{WORKER_URL}/public/license/validate"
        params = {"key": key.strip(), "machine_id": domain}
        response = requests.get(url, params=params, timeout=5)

        if response.status_code == 200:
            data = response.json()
            if data.get("valid"):
                return True, data.get("reason", "OK"), data.get("plan", "free")
            else:
                return False, data.get("reason", "License Invalid"), None
        else:
            return False, f"Worker Error: {response.status_code}", None

    except Exception as e:
        return False, f"CONNECTION ERROR: {str(e)}", None
@app.before_request
def enforce_security_pipeline():
    public = ['static', 'license_setup', 'emergency_unlock', 'dev_sync_patch', 'setup', 'login', 'whatsapp_webhook', 'forgot_password', 'internal_status']
    if request.endpoint in public or not request.endpoint: return

    conn = get_db(); st = conn.execute("SELECT * FROM settings WHERE id=1").fetchone(); conn.close()
    if not st or not st['license_key']: return redirect(url_for('license_setup'))
    
    expected_hash = generate_license_hash(st['last_checked'], st['license_status'], st['grace_start_date'])
    if st['license_hash'] and st['license_hash'] != expected_hash:
        return redirect(url_for('license_setup', msg="ডাটাবেস টেম্পারিং শনাক্ত হয়েছে! লাইসেন্স বাতিল করা হলো।"))

    # ── Emergency Code check (offline unlock) ──
    em_until = st['emergency_until'] if 'emergency_until' in st.keys() else ''
    if em_until:
        try:
            if date.today() <= datetime.strptime(em_until, '%Y-%m-%d').date():
                if st['is_setup'] == 0: return redirect(url_for('setup'))
                if "logged_in" not in session: return redirect(url_for('login'))
                return  # Emergency valid — allow
        except: pass

    if st['license_status'] == 'Grace' and st['grace_start_date']:
        g_date = datetime.strptime(st['grace_start_date'], "%Y-%m-%d").date()
        if (date.today() - g_date).days > 3: return redirect(url_for('license_setup', msg="আপনার লাইসেন্সের অফলাইন মেয়াদ শেষ! সফটওয়্যার লক করা হয়েছে। Emergency Code থাকলে নিচে দিন।"))

    today_str = date.today().isoformat()  #  FIX: ?date= param ignore — unlimited request hole বন্ধ
    if st['last_checked'] != today_str:
        inst_id = st['installation_id'] if 'installation_id' in st.keys() and st['installation_id'] else request.host
        is_valid, reason, fetched_plan = verify_with_master(st['license_key'], inst_id)
        conn = get_db()
        if is_valid: 
            new_hash = generate_license_hash(today_str, 'Active', 'None')
            conn.execute("UPDATE settings SET last_checked=?, license_status='Active', grace_start_date=NULL, license_hash=?, plan=? WHERE id=1", (today_str, new_hash, fetched_plan or 'free'))
        else: 
            #  ইন্টারনেট না থাকলে বা license invalid হলে Grace পিরিয়ড শুরু হবে
            g_start = today_str if not st['grace_start_date'] else st['grace_start_date']
            new_hash = generate_license_hash(today_str, 'Grace', g_start)
            conn.execute("UPDATE settings SET last_checked=?, license_status='Grace', grace_start_date=?, license_hash=? WHERE id=1", (today_str, g_start, new_hash))
        conn.commit(); conn.close()

    if st['is_setup'] == 0: return redirect(url_for('setup'))
    if "logged_in" not in session: return redirect(url_for('login'))

@app.context_processor
def inject_globals():
    try:
        conn = get_db(); set_data = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
        if not set_data: return dict()
        couriers = conn.execute("SELECT name FROM couriers").fetchall()
        sources = conn.execute("SELECT name FROM order_sources").fetchall()
        areas = conn.execute("SELECT name, default_charge FROM delivery_areas").fetchall()
        wallets = conn.execute("SELECT name FROM wallets").fetchall()
        warning = ""
        if set_data['license_status'] == 'Grace' and set_data['grace_start_date']:
            days_left = max(0, 3 - (date.today() - datetime.strptime(set_data['grace_start_date'], "%Y-%m-%d").date()).days)
            warning = f"️ ইন্টারনেট কানেকশন নেই! আর মাত্র {days_left} দিন পর সফটওয়্যারটি লক হয়ে যাবে।"
        
        #  NEW: Load User Permissions for Frontend UI
        user_perms = []
        if session.get("username") and session.get("role") != "superadmin":
            perms_data = conn.execute("SELECT permission FROM user_permissions WHERE username=?", (session.get("username"),)).fetchall()
            user_perms = [p['permission'] for p in perms_data]
            
        
        conn.close()
        # Plan level for frontend gating
        try:
            current_plan = (set_data['plan'] or 'free').lower()
        except:
            current_plan = 'free'
        plan_level = {"free": 1, "pro": 2, "premium": 3}.get(current_plan, 1)
        
        return dict(shop_name=set_data['shop_name'], logo_url=set_data['logo_url'], global_couriers=[c['name'] for c in couriers], global_order_sources=sources, global_delivery_areas=areas, global_wallets=[w['name'] for w in wallets], global_terms=set_data['terms_conditions'] or "", license_warning=warning, user_perms=user_perms, current_plan=current_plan, plan_level=plan_level)
    except Exception as e:
        import logging; logging.warning(f"inject_globals error: {e}")
        return dict()

def log_action(event_type, action, details="", undo_table=None, undo_data=None):
    try:
        conn = get_db(); u = session.get("username", "System")
        conn.execute("INSERT INTO security_log (event_type, username, action, details, undo_table, undo_data) VALUES (?,?,?,?,?,?)", (event_type, u, action, details, undo_table, undo_data))
        conn.commit(); conn.close()
    except Exception as e:
        import logging; logging.warning(f"log_action failed: {e}")

def record_inventory_movement(conn, item_code, item_name, movement_type, qty, unit_cost, ref_no, note=""):
    if qty <= 0: return
    qty = abs(int(qty)); unit_cost = float(unit_cost or 0)
    if movement_type in ("SALE", "DAMAGE", "SUPPLIER_RETURN"): qty = -qty
    conn.execute("INSERT INTO inventory_movements (item_code, item_name, movement_type, qty, unit_cost, total_cost, ref_no, note) VALUES (?,?,?,?,?,?,?,?)",
                 (item_code, item_name, movement_type, qty, unit_cost, round(qty * unit_cost, 2), ref_no, note))

def post_journal_entry(conn, event_type, ref_no, entry_date, description, lines):
    total_debit = round(sum(l.get("debit", 0) for l in lines), 2)
    total_credit = round(sum(l.get("credit", 0) for l in lines), 2)
    if total_debit <= 0 or abs(total_debit - total_credit) > 0.01: return
    conn.execute("INSERT INTO journal_entries (event_type, ref_no, entry_date, description, total_debit, total_credit, status) VALUES (?,?,?,?,?,?,?)",
                 (event_type, ref_no, entry_date, description, total_debit, total_credit, "POSTED"))
    journal_id = conn.execute("SELECT last_insert_rowid() as id").fetchone()["id"]
    for line in lines:
        conn.execute("INSERT INTO journal_lines (journal_id, account_code, debit, credit, line_note) VALUES (?,?,?,?,?)",
                     (journal_id, line["account_code"], round(line.get("debit", 0), 2), round(line.get("credit", 0), 2), line.get("line_note", "")))


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "logged_in" not in session or session.get("role") != "superadmin":
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated_function

#  NEW: Custom Permission Checker Decorator
def permission_required(module_name):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if "logged_in" not in session:
                return redirect(url_for("login"))
            
            # Superadmin shob page access korte parbe
            if session.get("role") == "superadmin":
                return f(*args, **kwargs)
                
            # Check if user has specific permission in DB
            conn = get_db()
            has_perm = conn.execute("SELECT 1 FROM user_permissions WHERE username=? AND permission=?", 
                                    (session.get("username"), module_name)).fetchone()
            conn.close()
            
            if not has_perm:
                return "<h2 style='color:red; text-align:center; margin-top:50px;'> আপনার এই পেজটি দেখার অনুমতি নেই!</h2>", 403
                
            return f(*args, **kwargs)
        return decorated_function
    return decorator
# =================  PLAN / TIER GATING =================
PLAN_LEVELS = {"free": 1, "pro": 2, "premium": 3}

def get_current_plan():
    """DB থেকে বর্তমান plan পড়া"""
    try:
        conn = get_db()
        row = conn.execute("SELECT plan FROM settings WHERE id=1").fetchone()
        conn.close()
        return (row['plan'] or 'free').lower() if row else 'free'
    except:
        return 'free'

def plan_required(min_plan):
    """Decorator: route টি শুধু min_plan বা তার উপরে access করতে পারবে"""
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            current = get_current_plan()
            if PLAN_LEVELS.get(current, 1) < PLAN_LEVELS.get(min_plan, 1):
                return render_template("upgrade.html",
                    current_plan=current,
                    required_plan=min_plan,
                    plan_levels=PLAN_LEVELS), 403
            return f(*args, **kwargs)
        return decorated
    return decorator

#  NEW: Check if invoice is locked
def is_invoice_locked(conn, invoice_no):
    """Check if invoice is locked due to auto-lock or manual lock"""
    lock_record = conn.execute("SELECT * FROM invoice_locks WHERE invoice_no=?", (invoice_no,)).fetchone()
    if lock_record:
        #  FIX: sqlite3.Row-কে dict-এ রূপান্তর করো যাতে .get() কাজ করে
        return True, dict(lock_record)
    
    # Check 24-hour auto-lock rule
    sale = conn.execute("SELECT date, status FROM sales WHERE invoice_no=?", (invoice_no,)).fetchone()
    if sale:
        #  FIX: datetime parsing robust করা হলো — SQLite বিভিন্ন format দিতে পারে
        try:
            date_str = sale['date']
            # SQLite থেকে আসা string-এ 'T' বা space দুটোই হতে পারে
            date_str = date_str.replace('T', ' ').strip()
            # Microseconds থাকলে কেটে দাও (fromisoformat এর জন্য)
            if '.' in date_str:
                date_str = date_str[:19]
            created_time = datetime.strptime(date_str, "%Y-%m-%d %H:%M:%S")
        except (ValueError, TypeError) as e:
            import logging
            logging.warning(f"is_invoice_locked: date parse error for {invoice_no}: {e}")
            # Parse করা না গেলে lock করবে না — safe fallback
            created_time = None

        if created_time:
            time_diff = datetime.now() - created_time
            if time_diff.total_seconds() >= 86400:  # 24 ঘণ্টা = 86400 সেকেন্ড
                return True, {"reason": "Auto-locked (24 hours passed)", "locked_by": "System"}
        if sale['status'] in ('Shipped', 'Delivered'):
            return True, {"reason": f"Auto-locked (Status: {sale['status']})", "locked_by": "System"}
    
    return False, None

#  NEW: Log invoice edit
def log_invoice_edit(conn, invoice_no, field_name, old_value, new_value, reason=""):
    username = session.get("username", "System")
    conn.execute("INSERT INTO invoice_edits (invoice_no, edited_by, field_name, old_value, new_value, reason) VALUES (?,?,?,?,?,?)",
                 (invoice_no, username, field_name, str(old_value), str(new_value), reason))

#  NEW: Check for anomalies
def check_anomalies(conn, invoice_no):
    """Detect suspicious transactions"""
    sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (invoice_no,)).fetchone()
    if not sale:
        return []
    
    alerts = []
    
    # 1. Price drop anomaly (selling at <10% of buy price)
    items = conn.execute("SELECT si.item_code, si.qty, si.price, p.buy_price FROM sale_items si JOIN products p ON si.item_code=p.item_code WHERE si.invoice_no=?", (invoice_no,)).fetchall()
    for it in items:
        if it['buy_price'] > 0 and it['price'] < (it['buy_price'] * 0.1):
            alerts.append({
                "type": "price_drop",
                "severity": "high",
                "message": f"সন্দেহজনক দাম: {it['item_code']} {it['price']}৳ (ক্রয়: {it['buy_price']}৳)"
            })
    
    # 2. Large transaction (>100k)
    if sale['net_payable'] > 100000:
        alerts.append({
            "type": "large_transaction",
            "severity": "medium",
            "message": f"বড় লেনদেন: ৳{sale['net_payable']:,.0f}"
        })
    
    # 3. Same customer repeated returns
    return_count = conn.execute("SELECT COUNT(*) as c FROM returns WHERE customer_name=? AND date > datetime('now', '-7 days')", (sale['customer_name'],)).fetchone()['c']
    if return_count > 2:
        alerts.append({
            "type": "repeat_returns",
            "severity": "medium",
            "message": f"একই customer ৭ দিনে {return_count} বার return করছে"
        })
    
    # 4. Zero discount suspicious (might be fraud prevention)
    if sale['discount'] == 0 and len(items) > 5:
        alerts.append({
            "type": "no_discount",
            "severity": "low",
            "message": f"অনেক items কিনেও কোনো discount নেই (discount: {sale['discount']})"
        })
    
    # Store alerts if any
    for alert in alerts:
        conn.execute("INSERT INTO anomaly_alerts (alert_type, invoice_no, description, severity) VALUES (?,?,?,?)",
                     (alert['type'], invoice_no, alert['message'], alert['severity']))
    
    return alerts
# =================  3. AUTH, SETUP & DEV BACKDOOR =================
@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        u = request.form.get("username"); p = request.form.get("password")
        ip = request.remote_addr
        conn = get_db()
        # Brute force check — ৫ মিনিটে ৫ বারের বেশি হলে lock
        recent_fails = conn.execute(
            "SELECT COUNT(*) as c FROM login_attempts WHERE username=? AND ip=? AND attempt_time > datetime('now','-5 minutes')",
            (u, ip)).fetchone()['c']
        if recent_fails >= 5:
            users = conn.execute("SELECT username, role FROM users ORDER BY role").fetchall()
            conn.close()
            return render_template("login.html", error="অনেকবার ভুল চেষ্টা! ৫ মিনিট পর আবার চেষ্টা করুন।", users=users)
        user = conn.execute("SELECT * FROM users WHERE username=?", (u,)).fetchone()
        if user and verify_password(p, user["password"]):
            # পুরনো plaintext password থাকলে এখন hash করে save করো
            if user["password"] == p:
                conn.execute("UPDATE users SET password=? WHERE username=?", (hash_password(p), u))
                conn.commit()
            # পুরনো failed attempts মুছে দাও
            conn.execute("DELETE FROM login_attempts WHERE username=? AND ip=?", (u, ip))
            session.permanent = False
            session.update({"logged_in": True, "username": u, "role": user["role"]}); conn.close()
            log_action("LOGIN", "User Login", f"User {u} logged in successfully.")
            return redirect(url_for("home"))
        # Failed attempt রেকর্ড করো
        conn.execute("INSERT INTO login_attempts (username, ip) VALUES (?,?)", (u, ip))
        conn.commit()
        users = conn.execute("SELECT username, role FROM users ORDER BY role").fetchall()
        conn.close()
        return render_template("login.html", error="ভুল পাসওয়ার্ড!", users=users)
    conn = get_db()
    users = conn.execute("SELECT username, role FROM users ORDER BY role").fetchall()
    conn.close()
    return render_template("login.html", users=users)

@app.route("/logout")
def logout(): session.clear(); return redirect(url_for("login"))

@app.route("/forgot_password", methods=["GET", "POST"])
def forgot_password():
    conn = get_db()
    step = "1"; error = ""; sec_q = ""; username_val = "admin"
    if request.method == "POST":
        step = request.form.get("step", "1")
        username_val = request.form.get("username", "admin")
        if step == "1":
            user = conn.execute("SELECT * FROM users WHERE username=? AND role='superadmin'", (username_val,)).fetchone()
            if user:
                step = "2"
                row = conn.execute("SELECT sec_q FROM users WHERE username=?", (username_val,)).fetchone()
                if row: sec_q = row["sec_q"]
            else:
                error = "ভুল Username!"; step = "1"
        elif step == "2":
            q = request.form.get("sec_q", ""); a = request.form.get("sec_a", "")
            user = conn.execute("SELECT * FROM users WHERE username=? AND sec_q=? AND sec_a=?", (username_val, q, hash_password(a))).fetchone()
            if user:
                step = "3"
            else:
                error = "উত্তর ভুল!"; step = "2"
                row = conn.execute("SELECT sec_q FROM users WHERE username=?", (username_val,)).fetchone()
                if row: sec_q = row["sec_q"]
        elif step == "3":
            new_p = request.form.get("new_password", "")
            if new_p:
                conn.execute("UPDATE users SET password=? WHERE username=?", (hash_password(new_p), username_val))
                conn.commit(); conn.close()
                return redirect(url_for("login"))
    conn.close()
    return render_template("forgot_password.html", step=step, error=error, sec_q=sec_q, username=username_val)

@app.route("/whatsapp_webhook", methods=["GET", "POST"])
def whatsapp_webhook():
    # WhatsApp webhook verification
    if request.method == "GET":
        verify_token = request.args.get("hub.verify_token", "")
        challenge = request.args.get("hub.challenge", "")
        if verify_token == "pagla_erp_wa_token":
            return challenge, 200
        return "Forbidden", 403
    # Incoming message save
    try:
        data = request.get_json(silent=True) or {}
        entry = data.get("entry", [{}])[0]
        changes = entry.get("changes", [{}])[0]
        value = changes.get("value", {})
        messages = value.get("messages", [])
        for msg in messages:
            mobile = msg.get("from", "")
            text = msg.get("text", {}).get("body", "")
            if mobile and text:
                conn = get_db()
                conn.execute("INSERT INTO whatsapp_leads (mobile, message) VALUES (?,?)", (mobile, text))
                conn.commit(); conn.close()
    except: pass
    return jsonify({"status": "ok"})

@app.route("/license_setup", methods=["GET", "POST"])
def license_setup():
    msg = request.args.get("msg", "")
    if request.method == "POST":
        key = request.form.get("license_key", "").strip()
        conn = get_db(); st = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
        inst_id = st['installation_id'] if 'installation_id' in st.keys() and st['installation_id'] else request.host
        is_valid, reason, fetched_plan = verify_with_master(key, inst_id)
        if is_valid:
            today_str = date.today().isoformat()
            new_hash = generate_license_hash(today_str, 'Active', 'None')
            conn.execute("UPDATE settings SET license_key=?, license_status='Active', grace_start_date=NULL, last_checked=?, license_hash=?, plan=? WHERE id=1", (key, today_str, new_hash, fetched_plan or 'free'))
            conn.commit(); conn.close()
            return redirect(url_for('home'))
        else: msg = reason
        conn.close()
    return render_template("license_setup.html", msg=msg)

@app.route("/emergency_unlock", methods=["POST"])
def emergency_unlock():
    """Emergency Code দিয়ে ৭ দিনের জন্য offline unlock"""
    code_input = request.form.get("emergency_code", "").strip().replace("-", "").upper()
    conn = get_db()
    st = conn.execute("SELECT license_key FROM settings WHERE id=1").fetchone()
    conn.close()

    if not st or not st['license_key']:
        return redirect(url_for('license_setup', msg="License key পাওয়া যায়নি!"))

    # আজকের valid code তৈরি করো
    today_str  = date.today().isoformat()
    raw        = f"{st['license_key'].strip()}{today_str}{EMERGENCY_SALT}"
    valid_code = hashlib.sha256(raw.encode()).hexdigest()[:8].upper()

    if code_input == valid_code:
        em_until = (date.today() + timedelta(days=7)).isoformat()
        conn2 = get_db()
        conn2.execute("UPDATE settings SET emergency_until=? WHERE id=1", (em_until,))
        conn2.commit(); conn2.close()
        log_action("EMERGENCY_UNLOCK", "Emergency Code Used", f"Unlocked until {em_until}")
        return redirect(url_for('home'))
    else:
        return redirect(url_for('license_setup', msg=" Emergency Code ভুল! আপনার সরবরাহকারীর সাথে যোগাযোগ করুন।"))

@app.route("/setup", methods=["GET", "POST"])
def setup():
    # --- নতুন কোড শুরু (এখানে বসাবেন) ---
    conn = get_db()
    is_setup = conn.execute("SELECT is_setup FROM settings WHERE id=1").fetchone()
    if is_setup and is_setup['is_setup'] == 1:
        conn.close()
        return redirect(url_for("login"))
    conn.close()
    # --- নতুন কোড শেষ ---

    if request.method == "POST":
        shop = request.form.get("shop_name")
        admin_username = request.form.get("admin_username") # HTML form থেকে username নিলাম
        admin_p = request.form.get("admin_password")
        sq = request.form.get("sec_q")
        sa = request.form.get("sec_a")
        
        conn = get_db()
        conn.execute("UPDATE settings SET shop_name=?, is_setup=1 WHERE id=1", (shop,))
        
        # admin_username ডাইনামিক করে দিলাম, আর staff এর লাইনটা মুছে দিলাম
        conn.execute("INSERT OR REPLACE INTO users (id, username, password, role, sec_q, sec_a) VALUES (1, ?, ?, 'superadmin', ?, ?)", 
                     (admin_username, hash_password(admin_p), sq, hash_password(sa)))
        
        #  কাস্টম ১০টি প্রোডাক্ট সেভ করা
        p_codes = request.form.getlist("p_code[]"); p_names = request.form.getlist("p_name[]")
        p_buys = request.form.getlist("p_buy[]"); p_sells = request.form.getlist("p_sell[]"); p_stocks = request.form.getlist("p_stock[]")
        
        for i in range(len(p_names)):
            if p_names[i].strip():
                conn.execute("INSERT INTO products (item_code, item_name, buy_price, sell_price, stock) VALUES (?,?,?,?,?)", 
                             (p_codes[i], p_names[i], float(p_buys[i] or 0), float(p_sells[i] or 0), int(p_stocks[i] or 0)))

        #  পার্টির ওপেনিং ব্যালেন্স বা বকেয়া সেভ করা
        party_names = request.form.getlist("party_name[]"); party_dues = request.form.getlist("party_due[]")
        for i in range(len(party_names)):
            if party_names[i].strip():
                p_code = f"SUP-{1001+i}"
                conn.execute("INSERT INTO parties (party_code, party_name, mobile, address) VALUES (?,?,'01700000000','N/A')", (p_code, party_names[i]))
                due_amt = float(party_dues[i] or 0)
                if due_amt > 0:
                    conn.execute("INSERT INTO purchases (pur_no, memo_no, party_name, total_cost, paid_amount, due_amount) VALUES (?,?,?,?,?,?)", 
                                 (f"OPEN-{p_code}", "Opening Balance", party_names[i], due_amt, 0, due_amt))

        conn.commit(); conn.close()
        session.update({"logged_in": True, "username": admin_username, "role": "superadmin"})
        return redirect(url_for("home"))
    return render_template("setup.html")

#  NEW: Full Dynamic Purchase Edit Route with History Tracking
@app.route("/edit_purchase/<pur_no>", methods=["GET", "POST"])
@permission_required("purchase_edit")
def edit_purchase(pur_no):
    conn = get_db()
    
    #  Auto-create purchase_edits table if not exists
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS purchase_edits (id INTEGER PRIMARY KEY AUTOINCREMENT, pur_no TEXT, edited_by TEXT, edited_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, field_name TEXT, old_value TEXT, new_value TEXT, reason TEXT)")
    except: pass

    purchase = conn.execute("SELECT * FROM purchases WHERE pur_no=?", (pur_no,)).fetchone()
    if not purchase:
        conn.close()
        return "Purchase not found!", 404
        
    if request.method == "POST":
        memo_no = request.form.get("memo_no")
        party_name = request.form.get("party_name")
        payment_method = request.form.get("payment_method")
        paid_amount = float(request.form.get("paid_amount") or 0)
        
        username = session.get("username", "System")
        
        #  Log Basic Info Changes
        if purchase['memo_no'] != memo_no:
            conn.execute("INSERT INTO purchase_edits (pur_no, edited_by, field_name, old_value, new_value, reason) VALUES (?,?,?,?,?,?)", (pur_no, username, "Memo No", purchase['memo_no'], memo_no, "Admin Info Edit"))
        if purchase['party_name'] != party_name:
            conn.execute("INSERT INTO purchase_edits (pur_no, edited_by, field_name, old_value, new_value, reason) VALUES (?,?,?,?,?,?)", (pur_no, username, "Supplier", purchase['party_name'], party_name, "Admin Info Edit"))
        
        #  1. Revert Old Items Stock (আগের কেনা মালগুলো গোডাউন থেকে মাইনাস করা হলো)
        old_items = conn.execute("SELECT * FROM purchase_items WHERE pur_no=?", (pur_no,)).fetchall()
        for it in old_items:
            conn.execute("UPDATE products SET stock=MAX(0, stock-?) WHERE item_code=?", (it['qty'], it['item_code']))
        
        #  2. Delete old items
        conn.execute("DELETE FROM purchase_items WHERE pur_no=?", (pur_no,))
        
        #  3. Get new items from form
        codes = request.form.getlist("item_code[]")
        names = request.form.getlist("item_name[]")
        qtys = request.form.getlist("qty[]")
        bps = request.form.getlist("buy_price[]")
        sps = request.form.getlist("sell_price[]")
        
        total_cost = 0
        for i in range(len(codes)):
            ic = codes[i].strip()
            nm = names[i].strip()
            if not ic or not nm: continue
            q = int(qtys[i] or 0)
            bp = float(bps[i] or 0)
            sp = float(sps[i] or 0)
            tot = q * bp
            total_cost += tot
            
            # Insert new item
            conn.execute("INSERT INTO purchase_items (pur_no,item_code,item_name,qty,buy_price,sell_price,total) VALUES (?,?,?,?,?,?,?)", (pur_no, ic, nm, q, bp, sp, tot))
            
            #  4. Re-add to stock and update moving average price
            prod = conn.execute("SELECT * FROM products WHERE item_code=?", (ic,)).fetchone()
            if prod:
                ns = prod["stock"] + q
                avg = round(((prod["stock"] * prod["buy_price"]) + (q * bp)) / ns, 2) if ns > 0 else bp
                conn.execute("UPDATE products SET stock=?, buy_price=?, sell_price=?, max_sell_price=? WHERE item_code=?", (ns, avg, sp, sp, ic))
            else:
                conn.execute("INSERT INTO products (item_code,item_name,buy_price,sell_price,max_sell_price,stock) VALUES (?,?,?,?,?,?)", (ic, nm, bp, sp, sp, q))

        #  5. Handle Wallet Difference (পেমেন্টের তারতম্য হলে ওয়ালেট অ্যাডজাস্ট)
        old_paid = purchase['paid_amount'] or 0
        diff = paid_amount - old_paid
        if diff != 0 and payment_method:
            matched = conn.execute("SELECT name FROM wallets WHERE name LIKE ?", (f"%{payment_method}%",)).fetchone()
            if matched:
                if diff > 0:
                    conn.execute("UPDATE wallets SET balance=balance-? WHERE name=?", (diff, matched['name']))
                else:
                    conn.execute("UPDATE wallets SET balance=balance+? WHERE name=?", (abs(diff), matched['name']))
        
        # Log Items Edit
        conn.execute("INSERT INTO purchase_edits (pur_no, edited_by, field_name, old_value, new_value, reason) VALUES (?,?,?,?,?,?)", (pur_no, username, "ITEMS & COST", f"Total: {purchase['total_cost']}", f"Total: {total_cost}", "Items updated"))

        # Update purchase record
        due = total_cost - paid_amount
        conn.execute("UPDATE purchases SET memo_no=?, party_name=?, payment_method=?, total_cost=?, paid_amount=?, due_amount=? WHERE pur_no=?",
                     (memo_no, party_name, payment_method, total_cost, paid_amount, due, pur_no))
        
        conn.commit()
        conn.close()
        log_action("PURCHASE_EDIT", "Purchase Fully Edited", f"Pur No: {pur_no} edited by admin")
        return redirect(url_for("edit_purchase", pur_no=pur_no, success=1))
        
    # --- GET Request Logic ---
    items = conn.execute("SELECT * FROM purchase_items WHERE pur_no=?", (pur_no,)).fetchall()
    parties = conn.execute("SELECT * FROM parties ORDER BY party_name ASC").fetchall()
    wallets = conn.execute("SELECT name FROM wallets").fetchall()
    products = conn.execute("SELECT * FROM products ORDER BY item_name ASC").fetchall()
    
    #  History Date Filter Logic
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    
    if start_date and end_date:
        edits = conn.execute("SELECT * FROM purchase_edits WHERE pur_no=? AND date(edited_at) BETWEEN ? AND ? ORDER BY edited_at DESC", (pur_no, start_date, end_date)).fetchall()
    else:
        edits = conn.execute("SELECT * FROM purchase_edits WHERE pur_no=? ORDER BY edited_at DESC", (pur_no,)).fetchall()

    conn.close()
    return render_template("edit_purchase.html", purchase=purchase, items=items, parties=parties, wallets=wallets, products=products, edits=edits, start_date=start_date, end_date=end_date)
# =================  4. DASHBOARD & BILLING =================
@app.route("/")
def home():
    conn = get_db(); today = date.today().isoformat()
    orders = conn.execute("SELECT COUNT(*) as c FROM sales WHERE date(date)=?", (today,)).fetchone()['c']
    dispatches = conn.execute("SELECT COUNT(*) as c FROM delivery_queue WHERE status='Shipped' AND date(date)=?", (today,)).fetchone()['c']
    expense = conn.execute("SELECT COALESCE(SUM(amount),0) as t FROM expenses WHERE date(date)=?", (today,)).fetchone()['t']
    purchases = conn.execute("SELECT COUNT(*) as c FROM purchases WHERE date(date)=?", (today,)).fetchone()['c']
    
    ts = conn.execute("SELECT COALESCE(SUM(subtotal - discount),0) as t FROM sales WHERE date(date)=?", (today,)).fetchone()["t"]
    pen = conn.execute("SELECT COUNT(*) as c FROM delivery_queue WHERE status='Pending'").fetchone()["c"]
    due_q = conn.execute("SELECT SUM(CASE WHEN courier_source != 'Shop Pickup' THEN (net_payable - courier_charge) ELSE net_payable END - COALESCE(paid_amount,0)) as t FROM sales WHERE status='Processing'").fetchone()

    # This Month Profit (শুধু superadmin-এর জন্য)
    month_str = date.today().strftime('%Y-%m')
    month_rev  = conn.execute("SELECT COALESCE(SUM(sale_revenue),0) as t FROM sales WHERE strftime('%Y-%m',date)=? AND status!='Cancelled'", (month_str,)).fetchone()['t']
    month_cogs = conn.execute("SELECT COALESCE(SUM(cogs_total),0) as t FROM sale_items si JOIN sales s ON si.invoice_no=s.invoice_no WHERE strftime('%Y-%m',s.date)=? AND s.status!='Cancelled'", (month_str,)).fetchone()['t']
    month_exp  = conn.execute("SELECT COALESCE(SUM(amount),0) as t FROM expenses WHERE strftime('%Y-%m',date)=?", (month_str,)).fetchone()['t']
    month_dmg  = conn.execute("SELECT COALESCE(SUM(loss_amount),0) as t FROM damage_logs WHERE strftime('%Y-%m',date)=?", (month_str,)).fetchone()['t']
    month_profit = int(month_rev - month_cogs - month_exp - month_dmg)

    lang = request.args.get('lang', 'en'); conn.close() 
    return render_template("index.html", today_sales=int(ts or 0), pending_delivery=pen, total_due=int(due_q["t"] or 0), orders=orders, dispatches=dispatches, expense=int(expense), purchases=purchases, lang=lang, month_profit=month_profit)

@app.route("/invoice")
@permission_required("invoice_view")
def invoice():
    conn = get_db()
    q = request.args.get("q", "").strip()
    page = int(request.args.get("page", 1))
    per_page = 20
    offset = (page - 1) * per_page

    if q:
        rows = conn.execute("SELECT * FROM sales WHERE invoice_no LIKE ? OR customer_name LIKE ? OR mobile LIKE ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (f"%{q}%", f"%{q}%", f"%{q}%", per_page, offset)).fetchall()
        total = conn.execute("SELECT COUNT(*) as c FROM sales WHERE invoice_no LIKE ? OR customer_name LIKE ? OR mobile LIKE ?",
            (f"%{q}%", f"%{q}%", f"%{q}%")).fetchone()['c']
    else:
        rows = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT ? OFFSET ?", (per_page, offset)).fetchall()
        total = conn.execute("SELECT COUNT(*) as c FROM sales").fetchone()['c']

    #  MISSING VARIABLES ADDED
    prods = conn.execute("SELECT * FROM products WHERE stock > 0 ORDER BY item_name ASC").fetchall()
    combo_list = conn.execute("SELECT * FROM combos ORDER BY combo_name ASC").fetchall()
    combos = []
    for c in combo_list:
        comps = conn.execute("SELECT * FROM combo_components WHERE combo_code=?", (c["combo_code"],)).fetchall()
        combos.append({"combo": c, "components": comps})
    
    recent_invoices = conn.execute("SELECT invoice_no, customer_name, net_payable, status, date FROM sales ORDER BY id DESC LIMIT 20").fetchall()
    bd_districts = ["Dhaka","Chittagong","Sylhet","Rajshahi","Khulna","Barisal","Rangpur","Mymensingh","Comilla","Narayanganj","Gazipur","Tangail","Bogra","Dinajpur","Jessore","Faridpur","Brahmanbaria","Noakhali","Cox's Bazar","Narsingdi","Jamalpur","Pabna","Sirajganj","Kushtia","Manikganj","Munshiganj","Habiganj","Moulvibazar","Sunamganj","Netrokona","Kishoreganj","Sherpur","Jashore","Satkhira","Bagerhat","Khagrachhari","Rangamati","Bandarban","Feni","Lakshmipur","Chandpur","Gopalganj","Madaripur","Shariatpur","Rajbari","Magura","Jhenaidah","Chuadanga","Meherpur","Narail","Pirojpur","Jhalokati","Patuakhali","Barguna","Bhola","Lalmonirhat","Nilphamari","Gaibandha","Kurigram","Thakurgaon","Panchagarh","Chapainawabganj","Naogaon","Natore","Joypurhat"]
    
    conn.close()
    total_pages = (total + per_page - 1) // per_page
    
    return render_template("invoice.html", 
                           sales=rows, q=q, page=page, total_pages=total_pages,
                           products=prods, combos=combos, bd_districts=bd_districts, recent_invoices=recent_invoices)

@app.route("/invoice/new")
@permission_required("invoice_create")
def invoice_new():
    conn = get_db()
    prods = conn.execute("SELECT * FROM products WHERE stock > 0 ORDER BY item_name ASC").fetchall()
    combo_list = conn.execute("SELECT * FROM combos ORDER BY combo_name ASC").fetchall()
    combos = []
    for c in combo_list:
        comps = conn.execute("SELECT * FROM combo_components WHERE combo_code=?", (c["combo_code"],)).fetchall()
        combos.append({"combo": c, "components": comps})
    # ডানপাশের হিস্ট্রির জন্য ডাটা টানা হলো
    recent_invoices = conn.execute("SELECT invoice_no, customer_name, net_payable, status, date FROM sales ORDER BY id DESC LIMIT 20").fetchall()
    conn.close()
    
    bd_districts = ["Dhaka","Chittagong","Sylhet","Rajshahi","Khulna","Barisal","Rangpur","Mymensingh","Comilla","Narayanganj","Gazipur","Tangail","Bogra","Dinajpur","Jessore","Faridpur","Brahmanbaria","Noakhali","Cox's Bazar","Narsingdi","Jamalpur","Pabna","Sirajganj","Kushtia","Manikganj","Munshiganj","Habiganj","Moulvibazar","Sunamganj","Netrokona","Kishoreganj","Sherpur","Jashore","Satkhira","Bagerhat","Khagrachhari","Rangamati","Bandarban","Feni","Lakshmipur","Chandpur","Gopalganj","Madaripur","Shariatpur","Rajbari","Magura","Jhenaidah","Chuadanga","Meherpur","Narail","Pirojpur","Jhalokati","Patuakhali","Barguna","Bhola","Lalmonirhat","Nilphamari","Gaibandha","Kurigram","Thakurgaon","Panchagarh","Chapainawabganj","Naogaon","Natore","Joypurhat"]
    return render_template("invoice.html", products=prods, combos=combos, bd_districts=bd_districts, recent_invoices=recent_invoices)

#  NEW: Invoice View Route
@app.route("/invoice/view/<invoice_no>")
@permission_required("invoice_view")
def invoice_view(invoice_no):
    conn = get_db()
    sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (invoice_no,)).fetchone()
    if not sale:
        conn.close()
        return "Invoice not found!", 404
    
    items = conn.execute("SELECT * FROM sale_items WHERE invoice_no=?", (invoice_no,)).fetchall()
    
    # Get edit history
    edits = conn.execute("SELECT * FROM invoice_edits WHERE invoice_no=? ORDER BY edited_at DESC", (invoice_no,)).fetchall()
    
    # Check if locked
    is_locked, lock_info = is_invoice_locked(conn, invoice_no)
    
    # Get anomaly alerts
    alerts = conn.execute("SELECT * FROM anomaly_alerts WHERE invoice_no=? AND is_resolved=0", (invoice_no,)).fetchall()
    
    conn.close()
    
    return render_template("invoice_view.html", 
                          sale=sale, 
                          items=items, 
                          edits=edits, 
                          is_locked=is_locked,
                          lock_info=lock_info,
                          alerts=alerts)

#  NEW: Invoice Print Route — নতুন Tab এ print পেজ খুলবে
@app.route("/invoice/print/<invoice_no>")
@permission_required("invoice_view")
def invoice_print_view(invoice_no):
    conn = get_db()
    sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (invoice_no,)).fetchone()
    if not sale:
        conn.close()
        return "Invoice not found!", 404
    items_raw = conn.execute("SELECT * FROM sale_items WHERE invoice_no=?", (invoice_no,)).fetchall()
    conn.close()

    sale = dict(sale)
    items = [dict(i) for i in items_raw]

    # delivery_type ঠিক করো DB data থেকে
    if sale.get('courier_source') == 'Shop Pickup':
        delivery_type = 'shop_pickup'
    elif sale.get('paid_amount', 0) and float(sale.get('paid_amount', 0)) > 0 and sale.get('courier_source') != 'Shop Pickup':
        delivery_type = 'courier_advance'
    else:
        delivery_type = 'cod'

    return render_template("invoice_print.html",
        invoice_no=sale['invoice_no'],
        c_name=sale['customer_name'],
        mobile=sale['mobile'],
        address=sale['address'],
        order_source=sale.get('order_source', ''),
        delivery_area=sale.get('delivery_area', ''),
        courier_source=sale['courier_source'],
        courier_charge=float(sale.get('courier_charge') or 0),
        discount=float(sale.get('discount') or 0),
        items=items,
        subtotal=float(sale.get('subtotal') or 0),
        net_payable=float(sale.get('net_payable') or 0),
        delivery_type=delivery_type,
        paid_amount=float(sale.get('paid_amount') or 0),
        advance_method=sale.get('advance_method', '')
    )

#  NEW: Full Dynamic Invoice Edit Route with History Filter
@app.route("/invoice/edit/<invoice_no>", methods=["GET", "POST"])
@permission_required("invoice_edit")
def invoice_edit(invoice_no):
    conn = get_db()
    sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (invoice_no,)).fetchone()
    
    if not sale:
        conn.close()
        return "Invoice not found!", 404
    
    # Check if locked
    is_locked, lock_info = is_invoice_locked(conn, invoice_no)
    
    if is_locked and not session.get("role") == "superadmin":
        conn.close()
        return f" এই Invoice locked! Reason: {lock_info.get('reason', 'Unknown')}", 403
    
    if request.method == "POST":
        #  1. Revert Old Stock First
        old_items = conn.execute("SELECT * FROM sale_items WHERE invoice_no=?", (invoice_no,)).fetchall()
        for it in old_items:
            if it['item_type'] == 'combo':
                comps = conn.execute("SELECT item_code, qty FROM combo_components WHERE combo_code=?", (it['item_code'],)).fetchall()
                for comp in comps:
                    conn.execute("UPDATE products SET stock=stock+? WHERE item_code=?", (comp['qty']*it['qty'], comp['item_code']))
            else:
                conn.execute("UPDATE products SET stock=stock+? WHERE item_code=?", (it['qty'], it['item_code']))

        #  2. Delete Old Items
        conn.execute("DELETE FROM sale_items WHERE invoice_no=?", (invoice_no,))

        #  3. Get new data from form
        new_customer_name = request.form.get("customer_name")
        new_mobile = request.form.get("mobile")
        new_address = request.form.get("address")
        new_district = request.form.get("district")
        new_discount = float(request.form.get("discount") or 0)
        
        codes = request.form.getlist("item_code[]")
        names = request.form.getlist("item_name[]")
        qtys = request.form.getlist("qty[]")
        prices = request.form.getlist("price[]")
        item_types = request.form.getlist("item_type[]")

        sub = 0
        for i in range(len(names)):
            nm = names[i].strip()
            if not nm: continue
            ic = codes[i].strip()
            itype = item_types[i] if i < len(item_types) else "product"
            q = int(qtys[i] or 1)
            pr = float(prices[i] or 0)
            tot = q * pr
            sub += tot

            #  4. Deduct Stock & Calc COGS
            if itype == "product":
                exists = conn.execute("SELECT * FROM products WHERE item_code=?", (ic,)).fetchone()
                cogs = round((exists["buy_price"] if exists else 0) * q, 2)
                conn.execute("UPDATE products SET stock=MAX(0, stock-?) WHERE item_code=?", (q, ic))
                conn.execute("INSERT INTO sale_items (invoice_no,item_code,item_name,qty,price,total,item_type,cogs_total) VALUES (?,?,?,?,?,?,?,?)", (invoice_no, ic, nm, q, pr, tot, itype, cogs))
            else:
                p_data = conn.execute("SELECT buy_price FROM products WHERE item_code=?", (ic,)).fetchone()
                cogs = round((p_data["buy_price"] if p_data else 0) * q, 2)
                comps = conn.execute("SELECT item_code, qty FROM combo_components WHERE combo_code=?", (ic,)).fetchall()
                for comp in comps:
                    conn.execute("UPDATE products SET stock=MAX(0, stock-?) WHERE item_code=?", (comp['qty']*q, comp['item_code']))
                conn.execute("INSERT INTO sale_items (invoice_no,item_code,item_name,qty,price,total,item_type,cogs_total) VALUES (?,?,?,?,?,?,?,?)", (invoice_no, ic, nm, q, pr, tot, itype, cogs))

        #  5. Update Sales Table
        new_net = sub + sale['courier_charge'] - new_discount
        
        log_invoice_edit(conn, invoice_no, "FULL_EDIT", "Old Items/Prices", "New Items/Prices", "Admin fully edited items & info")
        
        conn.execute("UPDATE sales SET customer_name=?, mobile=?, address=?, district=?, discount=?, subtotal=?, net_payable=?, sale_revenue=? WHERE invoice_no=?",
                     (new_customer_name, new_mobile, new_address, new_district, new_discount, sub, new_net, sub-new_discount, invoice_no))

        conn.commit()
        conn.close()
        log_action("INVOICE_EDIT", "Invoice Fully Updated", f"Invoice {invoice_no} items and fields updated")
        return redirect(url_for("invoice_edit", invoice_no=invoice_no, success=1))
    
    # --- GET LOGIC ---
    items = conn.execute("SELECT * FROM sale_items WHERE invoice_no=?", (invoice_no,)).fetchall()
    
    #  History Date Filter Logic
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    if start_date and end_date:
        edits = conn.execute("SELECT * FROM invoice_edits WHERE invoice_no=? AND date(edited_at) BETWEEN ? AND ? ORDER BY edited_at DESC", (invoice_no, start_date, end_date)).fetchall()
    else:
        edits = conn.execute("SELECT * FROM invoice_edits WHERE invoice_no=? ORDER BY edited_at DESC", (invoice_no,)).fetchall()
    
    # Dropdown এ প্রোডাক্ট দেখানোর জন্য
    prods = conn.execute("SELECT * FROM products ORDER BY item_name ASC").fetchall()
    combos = conn.execute("SELECT * FROM combos ORDER BY combo_name ASC").fetchall()
    
    conn.close()
    
    return render_template("invoice_edit.html",
                          sale=sale,
                          items=items,
                          edits=edits,
                          is_locked=is_locked,
                          lock_info=lock_info,
                          products=prods,
                          combos=combos,
                          start_date=start_date,
                          end_date=end_date)


#  NEW: Lock/Unlock Invoice
@app.route("/invoice/lock/<invoice_no>", methods=["POST"])
@permission_required("invoice_lock")
def invoice_lock(invoice_no):
    conn = get_db()
    reason = request.form.get("reason", "Manual lock by admin")
    username = session.get("username", "System")
    
    conn.execute("INSERT OR IGNORE INTO invoice_locks (invoice_no, locked_by, reason, can_unlock) VALUES (?,?,?,1)",
                 (invoice_no, username, reason))
    conn.commit()
    conn.close()
    log_action("INVOICE_LOCK", "Invoice Locked", f"Invoice {invoice_no} locked: {reason}")
    
    return redirect(url_for("invoice_view", invoice_no=invoice_no))

@app.route("/invoice/unlock/<invoice_no>", methods=["POST"])
@permission_required("invoice_lock")
def invoice_unlock(invoice_no):
    conn = get_db()
    
    # Only superadmin can unlock
    if session.get("role") != "superadmin":
        conn.close()
        return " শুধুমাত্র Admin unlock করতে পারবেন!", 403
    
    conn.execute("DELETE FROM invoice_locks WHERE invoice_no=?", (invoice_no,))
    conn.commit()
    conn.close()
    log_action("INVOICE_UNLOCK", "Invoice Unlocked", f"Invoice {invoice_no} unlocked by {session.get('username')}")
    
    return redirect(url_for("invoice_view", invoice_no=invoice_no))

@app.route("/save_invoice", methods=["POST"])
@permission_required("invoice_create")
def save_invoice():
    try:
        cn = request.form.get("customer_name", "Unknown"); mb = request.form.get("mobile", "")
        raw_address = request.form.get("address", "").strip()
        thana = request.form.get("thana", "").strip()
        ad = raw_address  # thana আলাদা column-এ যাবে, address-এ embed হবে না
        district = request.form.get("district", "").strip()
        os_ = request.form.get("order_source", "Direct"); da = request.form.get("delivery_area", "")
        disc = float(request.form.get("discount") or 0)
        delivery_type = request.form.get("delivery_type", "full_courier")
        advance_amt = float(request.form.get("advance_amount") or 0); advance_method = request.form.get("advance_method", ""); advance_txn_id = request.form.get("advance_txn_id", "")
        pickup_amt = float(request.form.get("shop_collected") or 0); pickup_wallet = request.form.get("pickup_wallet", "")
        codes = request.form.getlist("item_code[]"); names = request.form.getlist("item_name[]"); qtys = request.form.getlist("qty[]"); prices = request.form.getlist("price[]")
        item_types = request.form.getlist("item_type[]")

        conn = get_db(); sub = 0; items = []; total_cogs = 0
        
        #  FIX: ইনভয়েস নাম্বার জেনারেট করা হলো (Safe Method)
        st = conn.execute("SELECT invoice_start_no FROM settings WHERE id=1").fetchone()
        start_no = int(st["invoice_start_no"]) if st and st["invoice_start_no"] else 101
        
        last_sale = conn.execute("SELECT invoice_no FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        if last_sale and "-" in last_sale["invoice_no"]:
            try:
                last_num = int(last_sale["invoice_no"].split("-")[-1])
                inv_num = f"INV-{last_num + 1}"
            except:
                cnt = conn.execute("SELECT COUNT(*) as c FROM sales").fetchone()["c"]
                inv_num = f"INV-{start_no + cnt}"
        else:
            inv_num = f"INV-{start_no}" 

        for i in range(len(names)):
            nm = names[i].strip()
            if not nm: continue
            ic = codes[i].strip(); itype = item_types[i] if i < len(item_types) else "product"
            q = int(qtys[i] or 1); pr = float(prices[i] or 0)
            
            #  FIX: total এবং subtotal ক্যালকুলেট করা হলো
            tot = q * pr
            sub += tot

            if itype == "product":
                exists = conn.execute("SELECT * FROM products WHERE item_code=?", (ic,)).fetchone()
                if not exists or exists["stock"] < q:
                    conn.close()  #  FIX: conn leak বন্ধ
                    return f"<h2 style='color:red'> ভুল স্টক! {nm} এর স্টক নাই বা কম।</h2><a href='/invoice'>Go Back</a>"
                if exists['min_sell_price'] > 0 and (pr < exists['min_sell_price'] or pr > exists['max_sell_price']):
                    conn.close()  #  FIX: conn leak বন্ধ
                    return f"<h2 style='color:red'> দাম রেঞ্জের বাইরে! {nm} এর বিক্রয়মূল্য {exists['min_sell_price']} - {exists['max_sell_price']} এর মধ্যে হতে হবে।</h2><a href='/invoice'>Go Back</a>"
                
                #  FIX: cogs ক্যালকুলেট করা হলো
                cogs = round((exists["buy_price"] if exists else 0) * q, 2)
                total_cogs += cogs
                
                conn.execute("INSERT INTO sale_items (invoice_no,item_code,item_name,qty,price,total,item_type,cogs_total) VALUES (?,?,?,?,?,?,?,?)", (inv_num, ic, nm, q, pr, tot, itype, cogs))
                
                #  NEW FIX: Stock কমানো এবং Inventory Movement রেকর্ড করা
                conn.execute("UPDATE products SET stock=stock-? WHERE item_code=?", (q, ic))
                record_inventory_movement(conn, ic, nm, "SALE", q, exists["buy_price"] if exists else 0, inv_num, "Sale Issue")
                
                img_url = dict(exists).get("image_url", "") if exists else ""
                items.append({"name": nm, "qty": q, "price": pr, "total": tot, "type": itype, "image_url": img_url})
            else:
                p_data = conn.execute("SELECT buy_price FROM products WHERE item_code=?", (ic,)).fetchone()
                cogs = round((p_data["buy_price"] if p_data else 0) * q, 2)
                conn.execute("UPDATE products SET stock=MAX(0, stock-?) WHERE item_code=?", (q, ic))
                total_cogs += cogs
                conn.execute("INSERT INTO sale_items (invoice_no,item_code,item_name,qty,price,total,item_type,cogs_total) VALUES (?,?,?,?,?,?,?,?)", (inv_num, ic, nm, q, pr, tot, itype, cogs))
                record_inventory_movement(conn, ic, nm, "SALE", q, cogs/q if q>0 else 0, inv_num, "Sale Issue")
                items.append({"name": nm, "qty": q, "price": pr, "total": tot, "type": itype, "image_url": ""})
#  FIX: Discount Negative Bill Bug
        if disc > sub:
            disc = sub
        if delivery_type == "shop_pickup":
            cs = "Shop Pickup"; cc = 0; net = sub - disc
            paid_amount = min(pickup_amt, net); final_status = "Paid" if paid_amount >= net else "Processing"
            if paid_amount > 0 and pickup_wallet:
                conn.execute("UPDATE wallets SET balance=balance+? WHERE name=?", (paid_amount, pickup_wallet))
                conn.execute("INSERT INTO capital_transactions (type,wallet_name,amount,note) VALUES (?,?,?,?)", ("Deposit", pickup_wallet, paid_amount, f"Shop Pickup: {inv_num}"))
        else:
            cs = request.form.get("courier_source", "Steadfast"); cc = float(request.form.get("courier_charge") or 0)
            net = sub + cc - disc
            paid_amount = advance_amt if delivery_type == "courier_advance" else 0
            final_status = "Processing"
            if paid_amount > 0 and advance_method:
                wallets_all = conn.execute("SELECT name FROM wallets").fetchall()
                matched_wallet = next((w["name"] for w in wallets_all if advance_method.lower() in w["name"].lower()), None)
                if matched_wallet:
                    conn.execute("UPDATE wallets SET balance=balance+? WHERE name=?", (paid_amount, matched_wallet))
                    conn.execute("INSERT INTO capital_transactions (type,wallet_name,amount,note) VALUES (?,?,?,?)", ("Deposit", matched_wallet, paid_amount, f"Advance: {inv_num}"))
            conn.execute("INSERT INTO delivery_queue (invoice_no,customer_name,courier_name) VALUES (?,?,?)", (inv_num, cn, cs))
        conn.execute("INSERT INTO sales (invoice_no,customer_name,mobile,address,thana,district,order_source,delivery_area,courier_source,courier_charge,discount,subtotal,net_payable,sale_revenue,status,paid_amount,advance_method,advance_txn_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (inv_num, cn, mb, ad, thana, district, os_, da, cs, cc, disc, sub, net, sub-disc, final_status, paid_amount, advance_method, advance_txn_id))
        #  NEW: Check for anomalies
        # check_anomalies(conn, inv_num)
        
        conn.commit(); conn.close()
        log_action("INVOICE_CREATE", "New Sale", f"Invoice {inv_num} created for {cn}")
        
        # নতুন ফর্ম সাবমিটের কারণে এটি এমনিতেই নতুন ট্যাবে খুলবে
        return redirect(url_for('invoice_print_view', invoice_no=inv_num))
    
    except Exception as e:
        try:
            conn.close()  #  FIX: exception এ conn leak বন্ধ
        except Exception:
            pass
        return f"<h3 style='color:red'>Error: {e}</h3><a href='/invoice'>Back</a>"

@app.route("/due_collection", methods=["GET","POST"])
@plan_required("pro")
@permission_required("due_collection")
def due_collection():
    conn = get_db()
    if request.method == "POST":
        inv = request.form.get("invoice_no")
        action = request.form.get("action_type")
        
        #  শুধুমাত্র Collect এর লজিক আছে, ভুলে Return হওয়ার চান্স জিরো!
        collect_amt = 0  #  FIX: নামের ভুল এড়াতে if ব্লকের বাইরে initialize
        if inv and action == "collect":
            sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (inv,)).fetchone()
            if sale and sale["status"] == "Processing":
                is_courier = sale["courier_source"] and sale["courier_source"] != "Shop Pickup"
                target_due = sale["net_payable"] - sale["courier_charge"] if is_courier else sale["net_payable"]
                collect_amt = max(0, target_due - float(sale["paid_amount"] or 0))
                
                if collect_amt > 0:
                    conn.execute("UPDATE sales SET paid_amount = COALESCE(paid_amount,0) + ?, status='Paid' WHERE invoice_no=?", (collect_amt, inv))
                    if is_courier:
                        conn.execute("UPDATE couriers SET balance = COALESCE(balance,0) + ? WHERE name=?", (collect_amt, sale["courier_source"]))
                    else:
                        wal = request.form.get("collection_wallet", "Cash Box (Cash)")
                        conn.execute("UPDATE wallets SET balance=balance+? WHERE name=?", (collect_amt, wal))
            conn.commit()
        conn.close()
        log_action("DUE_COLLECTION", "Collected", f"Amount: {collect_amt}, Invoice: {inv}")
        return redirect(url_for("due_collection"))

    #  FIX: s.mobile এবং s.address ডাটাবেস থেকে টানা হয়েছে সার্চের জন্য
    all_sales = conn.execute("SELECT s.date, s.invoice_no, s.customer_name, s.mobile, s.address, s.courier_source, s.net_payable, s.courier_charge, COALESCE(s.paid_amount,0) as paid_amount, s.status, s.advance_method, s.advance_txn_id, COALESCE(dq.status,'Pending') as dq_status FROM sales s LEFT JOIN delivery_queue dq ON s.invoice_no=dq.invoice_no ORDER BY s.id DESC").fetchall()
    
    pending_sales = [s for s in all_sales if s["status"] == "Processing"]
    history_sales = [s for s in all_sales if s["status"] in ("Paid", "Returned")]

    active_collectible = [s for s in pending_sales if s["courier_source"] == "Shop Pickup" or s["dq_status"] == "Shipped"]
    locked_sales = [s for s in pending_sales if s["courier_source"] != "Shop Pickup" and s["dq_status"] != "Shipped"]

    wallets = conn.execute("SELECT name FROM wallets").fetchall()
    conn.close()
    return render_template("due_collection.html", sales=active_collectible, locked_sales=locked_sales, history=history_sales, wallets=wallets)

@app.route("/return_exchange", methods=["GET", "POST"])
@plan_required("pro")
@permission_required("return_exchange")
def return_exchange():
    conn = get_db()
    if request.method == "POST":
        action = request.form.get("action_type"); inv = request.form.get("invoice_no")
        sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (inv,)).fetchone()
        
        if not sale:
            conn.close(); return " ইনভয়েস পাওয়া যায়নি!", 400

        if action == "return":
            # Partial return: form থেকে selected item codes ও qty নাও
            return_codes = request.form.getlist("return_item_code[]")
            return_qtys  = request.form.getlist("return_item_qty[]")
            refund_amt   = float(request.form.get("refund_amount") or 0)
            reason       = request.form.get("reason", "")

            all_items = conn.execute("SELECT * FROM sale_items WHERE invoice_no=?", (inv,)).fetchall()
            returned_any = False

            for it in all_items:
                if it['item_code'] not in return_codes:
                    continue
                idx = return_codes.index(it['item_code'])
                ret_qty = int(return_qtys[idx] or 0)
                if ret_qty <= 0 or ret_qty > it['qty']:
                    continue
                returned_any = True

                if it['item_type'] == 'combo':
                    comps = conn.execute("SELECT item_code, qty FROM combo_components WHERE combo_code=?", (it['item_code'],)).fetchall()
                    for comp in comps:
                        conn.execute("UPDATE products SET stock=stock+? WHERE item_code=?", (comp['qty']*ret_qty, comp['item_code']))
                else:
                    # FIX: Regular item return এ stock ফিরে আসবে
                    conn.execute("UPDATE products SET stock=stock+? WHERE item_code=?", (ret_qty, it['item_code']))
                
                #  FIX: রিটার্ন করা আইটেমের টাকাও ইনভয়েস থেকে মাইনাস করা হলো যাতে আয় কমে যায়
                deduct_total = ret_qty * it['price']
                deduct_cogs = round((it['cogs_total'] / it['qty']) * ret_qty, 2) if it['qty'] > 0 else 0
                
                conn.execute("UPDATE sale_items SET qty=qty-?, total=total-?, cogs_total=cogs_total-? WHERE id=?", (ret_qty, deduct_total, deduct_cogs, it['id']))
                conn.execute("UPDATE sales SET subtotal=MAX(0,subtotal-?), net_payable=MAX(0,net_payable-?), sale_revenue=MAX(0,sale_revenue-?) WHERE invoice_no=?", (deduct_total, deduct_total, deduct_total, inv))  #  FIX: negative হওয়া বন্ধ

                conn.execute("INSERT INTO returns (date,invoice_no,customer_name,item_name,qty,refund_amount,reason) VALUES (CURRENT_TIMESTAMP,?,?,?,?,?,?)",
                             (inv, sale['customer_name'], it['item_name'], ret_qty, refund_amt, reason))

            if not returned_any:
                conn.close(); return " কোনো আইটেম সিলেক্ট করা হয়নি!", 400

            if sale['courier_source'] != 'Shop Pickup' and sale['courier_charge'] > 0:
                conn.execute("INSERT INTO expenses (category,amount,description) VALUES (?,?,?)",
                             ('Delivery Loss (Return)', sale['courier_charge'], f"Return Loss for {inv}"))
                conn.execute("UPDATE couriers SET balance=balance-? WHERE name=?", (sale['courier_charge'], sale['courier_source']))

            if refund_amt > 0:
                wal = request.form.get("wallet_used")
                conn.execute("UPDATE wallets SET balance=balance-? WHERE name=?", (refund_amt, wal))

            #  NEW: paid_amount থেকে refund বাদ দাও
            conn.execute("UPDATE sales SET status='Returned', is_returned=1, paid_amount=MAX(0, COALESCE(paid_amount,0)-?) WHERE invoice_no=?",
                         (refund_amt, inv))
            conn.commit(); conn.close()
            log_action("RETURN_ORDER", "Partial/Full Return", f"Invoice {inv} returned. Refund: {refund_amt}")
            return redirect(url_for("return_exchange"))

        elif action == "exchange":
            #  FIX 1: কাস্টমার যে আইটেমটি ফেরত দিচ্ছে, শুধুমাত্র সেটার স্টক প্লাস করা হবে
            ret_code = request.form.get("exchange_return_code", "").strip() 
            ret_qty = int(request.form.get("exchange_return_qty") or 0)
            
            if ret_code and ret_qty > 0:
                old_item = conn.execute("SELECT * FROM sale_items WHERE invoice_no=? AND item_code=?", (inv, ret_code)).fetchone()
                if old_item and ret_qty <= old_item['qty']:
                    if old_item['item_type'] == 'combo':
                        comps = conn.execute("SELECT item_code, qty FROM combo_components WHERE combo_code=?", (ret_code,)).fetchall()
                        for comp in comps:
                            conn.execute("UPDATE products SET stock=stock+? WHERE item_code=?", (comp['qty']*ret_qty, comp['item_code']))
                    else:
                        conn.execute("UPDATE products SET stock=stock+? WHERE item_code=?", (ret_qty, ret_code))

            #  FIX 2: একাধিক নতুন আইটেমের স্টক কাটা
            new_item_codes = request.form.getlist("new_item_code[]")
            new_qtys = request.form.getlist("new_qty[]")
            
            for i in range(len(new_item_codes)):
                new_item_code = new_item_codes[i].strip()
                new_qty = int(new_qtys[i] or 0)
                
                if new_item_code and new_qty > 0:
                    is_combo = conn.execute("SELECT * FROM combos WHERE combo_code=?", (new_item_code,)).fetchone()
                    if is_combo:
                        new_comps = conn.execute("SELECT item_code, qty FROM combo_components WHERE combo_code=?", (new_item_code,)).fetchall()
                        for n_comp in new_comps:
                            conn.execute("UPDATE products SET stock=MAX(0,stock-?) WHERE item_code=?", (n_comp['qty']*new_qty, n_comp['item_code']))
                    else:
                        conn.execute("UPDATE products SET stock=MAX(0,stock-?) WHERE item_code=?", (new_qty, new_item_code))

            #  FIX 3: ডাটাবেসে স্পেসিফিক হিস্ট্রি সেভ করা
            pay_adjust = float(request.form.get("payment_adjust") or 0)
            reason = request.form.get("reason", "")
            
            # একাধিক আইটেম ডাটাবেসে সেভ করার জন্য
            new_item_str = ", ".join([f"{new_item_codes[i]} (x{new_qtys[i]})" for i in range(len(new_item_codes)) if new_item_codes[i]])
            total_new_qty = sum([int(q) for q in new_qtys if q])
            
            conn.execute("INSERT INTO exchanges (invoice_no,customer_name,return_item,return_qty,new_item,new_qty,payment_adjust,reason) VALUES (?,?,?,?,?,?,?,?)",
                         (inv, sale['customer_name'], ret_code or "Unknown", ret_qty, new_item_str, total_new_qty, pay_adjust, reason))

            #  NEW: payment_adjust wallet এ যোগ/বিয়োগ করা
            if pay_adjust != 0:
                wal = request.form.get("wallet_used", "")
                if wal:
                    if pay_adjust > 0:  # কাস্টমার বেশি দিলে
                        conn.execute("UPDATE wallets SET balance=balance+? WHERE name=?", (pay_adjust, wal))
                    else:  # কাস্টমারকে ফেরত দিতে হলে
                        conn.execute("UPDATE wallets SET balance=balance+? WHERE name=?", (pay_adjust, wal))
                    conn.execute("INSERT INTO capital_transactions (type,wallet_name,amount,note) VALUES (?,?,?,?)",
                                 ("Deposit" if pay_adjust > 0 else "Withdrawal", wal, abs(pay_adjust), f"Exchange Adjust: {inv}"))

            conn.execute("UPDATE sales SET status='Exchanged', is_returned=1 WHERE invoice_no=?", (inv,))
            conn.commit(); conn.close()
            log_action("EXCHANGE_ORDER", "Order Exchanged", f"Invoice {inv} exchanged. Returned: {ret_code}, Given: {new_item_str}")
            return redirect(url_for("return_exchange"))

    #  FIX: s.mobile এবং s.address হিস্ট্রি টেবিলের জন্য টানা হয়েছে
    returns = conn.execute("SELECT r.*, s.mobile, s.address FROM returns r LEFT JOIN sales s ON r.invoice_no = s.invoice_no ORDER BY r.id DESC").fetchall()
    exchanges = conn.execute("SELECT e.*, s.mobile, s.address FROM exchanges e LEFT JOIN sales s ON e.invoice_no = s.invoice_no ORDER BY e.id DESC").fetchall()
    wallets = conn.execute("SELECT name FROM wallets").fetchall()
    
    #  ড্রপডাউন দেখানোর জন্য products ডাটাবেস থেকে টানা হয়েছে
    products = conn.execute("SELECT * FROM products ORDER BY item_name ASC").fetchall()
    conn.close()
    return render_template("return_exchange.html", returns=returns, exchanges=exchanges, wallets=wallets, products=products)
@app.route("/api/get_invoice_data")
@permission_required("invoice_view")
def api_get_invoice_data():
    inv = request.args.get("invoice_no", "").strip()
    if not inv:
        return jsonify({"status": "error", "message": "Invoice number missing"})
    conn = get_db()
    sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (inv,)).fetchone()
    if not sale:
        conn.close()
        return jsonify({"status": "error", "message": "Invoice not found"})
    if sale['is_returned'] == 1:
        conn.close()
        return jsonify({"status": "error", "message": "এই invoice আগেই return/exchange হয়েছে"})
    items = conn.execute("SELECT * FROM sale_items WHERE invoice_no=?", (inv,)).fetchall()
    conn.close()
    return jsonify({
        "status": "ok",
        "customer_name": sale['customer_name'],
        "mobile": sale['mobile'],
        "address": sale['address'],
        "courier_source": sale['courier_source'],
        "net_payable": sale['net_payable'],
        "courier_charge": sale['courier_charge'],
        "items": [{"item_code": it['item_code'], "item_name": it['item_name'], "qty": it['qty'], "price": it['price']} for it in items]
    })

# =================  5. PURCHASE, SMART STOCK & PROCUREMENT =================
@app.route("/purchase", methods=["GET"])
@permission_required("purchase_view")
def purchase():
    conn = get_db()
    # ডাটাবেস থেকে সব সাপ্লায়ারের নাম এনে পেজে পাঠাবে
    parties = conn.execute("SELECT * FROM parties ORDER BY party_name ASC").fetchall()
    conn.close()
    return render_template("purchase.html", parties=parties)

@app.route("/pay_purchase_due", methods=["POST"])
@permission_required("purchase_edit")
def pay_purchase_due():
    pur_no = request.form.get("pur_no")
    pay_amt = float(request.form.get("pay_amount") or 0)
    wallet_name = request.form.get("wallet_name", "")
    conn = get_db()
    
    pur = conn.execute("SELECT * FROM purchases WHERE pur_no=?", (pur_no,)).fetchone()
    if not pur or pay_amt <= 0:
        conn.close()
        return " ভুল ডাটা!", 400
    
    actual_pay = min(pay_amt, pur['due_amount'])  # বেশি দিতে পারবে না
    
    conn.execute("UPDATE purchases SET paid_amount=paid_amount+?, due_amount=due_amount-? WHERE pur_no=?",
                 (actual_pay, actual_pay, pur_no))
    
    if wallet_name:
        conn.execute("UPDATE wallets SET balance=balance-? WHERE name=?", (actual_pay, wallet_name))
        conn.execute("INSERT INTO capital_transactions (type,wallet_name,amount,note) VALUES (?,?,?,?)",
                     ("Withdrawal", wallet_name, actual_pay, f"Purchase Due Paid: {pur_no}"))
    
    conn.commit(); conn.close()
    log_action("PURCHASE_DUE_PAID", "Due Payment", f"{pur_no} - Paid: {actual_pay}")
    return redirect(url_for("purchase_history"))
# =================  PURCHASE & STOCK FIX =================
@app.route("/save_purchase", methods=["POST"])
@permission_required("purchase_create")
def save_purchase():
    pn = request.form.get("party_name"); mn = request.form.get("memo_no"); pm = request.form.get("payment_method"); paid = float(request.form.get("paid_amount") or 0)
    codes = request.form.getlist("item_code[]"); names_ = request.form.getlist("item_name[]"); qtys_ = request.form.getlist("qty[]"); bps = request.form.getlist("buy_price[]")
    min_sps = request.form.getlist("min_sell_price[]"); max_sps = request.form.getlist("max_sell_price[]")
    categories = request.form.getlist("category[]")
    colors = request.form.getlist("color[]")
    sizes = request.form.getlist("size[]")
    
    image_url = ""
    file = request.files.get("product_image")
    if file and file.filename != '':
        filename = secure_filename(file.filename)
        if filename.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')):
            save_dir = os.path.join(app.config['UPLOAD_FOLDER'], 'products')
            os.makedirs(save_dir, exist_ok=True)
            new_filename = f"{secrets.token_hex(4)}_{filename}"
            filepath = os.path.join(save_dir, new_filename)
            file.save(filepath)
            image_url = f"/static/uploads/products/{new_filename}"
        else:
            return f"<h2 style='color:red'> Error: Only image files are allowed!</h2><a href='/purchase'>Go Back</a>"
    
    conn = get_db()
    try:
        if not conn.execute("SELECT id FROM parties WHERE party_name=?", (pn,)).fetchone():
            conn.close(); return f"<h2 style='color:red'> সাপ্লায়ার নাম ডাটাবেসে নেই! Purchase সেভ হবে না!</h2><a href='/purchase'>Go Back</a>"
            
        #  FIX: Safe Purchase Number Generation
        st = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
        start_no = int(st["purchase_start_no"]) if st and "purchase_start_no" in st.keys() and st["purchase_start_no"] else 1
        
        last_pur = conn.execute("SELECT pur_no FROM purchases ORDER BY id DESC LIMIT 1").fetchone()
        if last_pur and "-" in last_pur["pur_no"]:
            try:
                last_num = int(last_pur["pur_no"].split("-")[-1])
                pno = f"PUR-{last_num + 1}"
            except:
                cnt = conn.execute("SELECT COUNT(*) as c FROM purchases").fetchone()["c"]
                pno = f"PUR-{start_no + cnt}"
        else:
            pno = f"PUR-{start_no}"
            
        total = 0
        for i in range(len(codes)):
            final_cd = codes[i].strip(); nm = names_[i].strip()
            cat = categories[i].strip() if i < len(categories) else "General"
            col = colors[i].strip() if i < len(colors) else ""
            sz = sizes[i].strip() if i < len(sizes) else ""
            if final_cd and nm:
                q = int(qtys_[i] or 0); bp = float(bps[i] or 0); min_sp = float(min_sps[i] or 0); max_sp = float(max_sps[i] or 0)
                t = q * bp; total += t
                
                conn.execute("INSERT INTO purchase_items (pur_no,item_code,item_name,qty,buy_price,sell_price,total) VALUES (?,?,?,?,?,?,?)", (pno, final_cd, nm, q, bp, max_sp, t))
                prod = conn.execute("SELECT * FROM products WHERE item_code=?", (final_cd,)).fetchone()
                if prod: 
                    ns = prod["stock"] + q; avg = round(((prod["stock"] * prod["buy_price"]) + (q * bp)) / ns) if ns > 0 else bp
                    prod_dict = dict(prod)
                    final_img = image_url if image_url else prod_dict.get("image_url", "")
                    conn.execute("UPDATE products SET stock=?, buy_price=?, min_sell_price=?, max_sell_price=?, sell_price=?, image_url=? WHERE item_code=?", (ns, avg, min_sp, max_sp, max_sp, final_img, final_cd))
                else: 
                    conn.execute("INSERT INTO products (item_code,item_name,category,color,size,buy_price,sell_price,min_sell_price,max_sell_price,stock,image_url) VALUES (?,?,?,?,?,?,?,?,?,?,?)", 
                                 (final_cd, nm, cat, col, sz, bp, max_sp, min_sp, max_sp, q, image_url))
                record_inventory_movement(conn, final_cd, nm, "PURCHASE", q, bp, pno, "Supplier purchase")
                
        due = total - paid
        conn.execute("INSERT INTO purchases (pur_no,memo_no,party_name,payment_method,total_cost,paid_amount,due_amount) VALUES (?,?,?,?,?,?,?)", (pno, mn, pn, pm, total, paid, due))
        
        # FIX: Wallet খুঁজে বের করো payment method দিয়ে
        matched = conn.execute("SELECT name FROM wallets WHERE name LIKE ?", (f"%{pm}%",)).fetchone()
        if matched and paid > 0:
            conn.execute("INSERT INTO capital_transactions (type,wallet_name,amount,note) VALUES (?,?,?,?)",
                         ("Withdrawal", matched['name'], paid, f"Purchase Payment: {pno}"))
                
        conn.commit()
        log_action("PURCHASE_ENTRY", "New Purchase", f"Purchase {pno} from {pn}")
        conn.close()
        return redirect(url_for("stock"))
        
    except Exception as e:
        try: 
            conn.rollback()
            conn.close()
        except: 
            pass
        return f"<h3 style='color:red'> Purchase সেভ হয়নি! Error: {e}</h3><a href='/purchase'>Go Back</a>"

@app.route("/combos", methods=["GET", "POST"])
@plan_required("pro")
@permission_required("inventory_edit")
def combos():
    conn = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add_combo":
            c_name = request.form.get("combo_name")
            c_code = request.form.get("combo_code", "").strip().upper()
            c_buy = float(request.form.get("buy_price") or 0)
            c_price = float(request.form.get("sell_price") or 0)
            comp_codes = request.form.getlist("comp_code[]")
            comp_qtys = request.form.getlist("comp_qty[]")
            conn.execute("INSERT OR IGNORE INTO combos (combo_code, combo_name, buy_price, sell_price) VALUES (?,?,?,?)", (c_code, c_name, c_buy, c_price))
            for i in range(len(comp_codes)):
                code = comp_codes[i].strip().upper()
                qty = int(comp_qtys[i]) if i < len(comp_qtys) and comp_qtys[i] else 1
                if code:
                    prod = conn.execute("SELECT item_name FROM products WHERE item_code=?", (code,)).fetchone()
                    comp_name = prod['item_name'] if prod else code
                    conn.execute("INSERT INTO combo_components (combo_code, item_code, item_name, qty) VALUES (?,?,?,?)", (c_code, code, comp_name, qty))
            conn.commit()
            log_action("COMBO_CREATE", "New Combo Created", f"Code: {c_code}")
        elif action == "delete_combo":
            c_code = request.form.get("combo_code")
            conn.execute("DELETE FROM combos WHERE combo_code=?", (c_code,))
            conn.execute("DELETE FROM combo_components WHERE combo_code=?", (c_code,))
            conn.commit()
        conn.close()
        return redirect(url_for("combos"))

    combos_raw = conn.execute("SELECT * FROM combos ORDER BY id DESC").fetchall()
    combo_details = []
    for c in combos_raw:
        comps = conn.execute("SELECT * FROM combo_components WHERE combo_code=?", (c["combo_code"],)).fetchall()
        combo_details.append({"combo": dict(c), "components": [dict(cp) for cp in comps]})
    products = conn.execute("SELECT * FROM products ORDER BY item_name ASC").fetchall()
    conn.close()
    return render_template("combos.html", combos=combo_details, products=products)

@app.route("/stock", methods=["GET", "POST"])
@permission_required("inventory_view")
def stock():
    conn = get_db()
    if request.method == "POST" and "add_combo" in request.form:
        c_name = request.form.get("combo_name")
        c_code = request.form.get("combo_code").strip().upper()
        c_price = float(request.form.get("sell_price") or 0)
        comp_codes = request.form.getlist("comp_code[]")
        comp_qtys = request.form.getlist("comp_qty[]")
        
        conn.execute("INSERT OR IGNORE INTO combos (combo_code, combo_name, sell_price) VALUES (?,?,?)", (c_code, c_name, c_price))
        for i in range(len(comp_codes)):
            code = comp_codes[i].strip().upper()
            qty = int(comp_qtys[i]) if i < len(comp_qtys) else 1
            if code:
                prod = conn.execute("SELECT item_name FROM products WHERE item_code LIKE ? LIMIT 1", (code+'%',)).fetchone()
                c_name_part = prod['item_name'].split('(')[0].strip() if prod else code
                conn.execute("INSERT INTO combo_components (combo_code, item_code, item_name, qty) VALUES (?,?,?,?)", (c_code, code, c_name_part, qty))
        conn.commit()
        log_action("COMBO_CREATE", "New Combo Created", f"Code: {c_code}")
        return redirect(url_for("stock"))

    p_query = """
    SELECT p.*,
           (SELECT date(MIN(s.date)) FROM sale_items si JOIN sales s ON si.invoice_no = s.invoice_no WHERE si.item_code = p.item_code) as first_sale,
           (SELECT SUM(qty) FROM sale_items WHERE item_code = p.item_code) as total_sold
    FROM products p ORDER BY p.id DESC
    """
    prods = conn.execute(p_query).fetchall()
    
    grouped_products = {}
    for p in prods:
        #  FIX: dict() use kora hoyeche
        p_dict = dict(p)
        base_code = p_dict["item_code"].split('-')[0]
        base_name = p_dict["item_name"].split('(')[0].strip()
        if base_code not in grouped_products:
            grouped_products[base_code] = {
                "base_code": base_code, "base_name": base_name, "category": p_dict["category"],
                "image_url": p_dict.get("image_url", ""), "total_stock": 0, "variants": []
            }
        grouped_products[base_code]["variants"].append(p_dict)
        grouped_products[base_code]["total_stock"] += p_dict["stock"]
        
    grouped_list = list(grouped_products.values())
    
    combos_raw = conn.execute("SELECT * FROM combos ORDER BY id DESC").fetchall()
    combo_details = []
    for c in combos_raw:
        comps = conn.execute("SELECT item_code, item_name, qty FROM combo_components WHERE combo_code=?", (c["combo_code"],)).fetchall()
        dyn_stock = 999999
        for cp in comps:
            total_comp_stock = conn.execute("SELECT SUM(stock) as s FROM products WHERE item_code LIKE ?", (cp["item_code"]+'%',)).fetchone()["s"] or 0
            possible = total_comp_stock // cp["qty"] if cp["qty"] > 0 else 0
            if possible < dyn_stock: dyn_stock = possible
        if dyn_stock == 999999: dyn_stock = 0
        cdict = dict(c)
        cdict["dyn_stock"] = dyn_stock
        combo_details.append({"combo": cdict, "components": [dict(cp) for cp in comps]})
        
    conn.close()
    return render_template("stock.html", grouped_products=grouped_list, combos=combo_details)

# =================  PARTY MANAGEMENT & LEDGER =================
@app.route("/party", methods=["GET"])
@plan_required("pro")
@permission_required("parties_manage")
def party():
    conn = get_db()
    parties = conn.execute("SELECT * FROM parties ORDER BY id DESC").fetchall()
    conn.close()
    return render_template("party.html", parties=parties)

@app.route("/save_party", methods=["POST"])
@plan_required("pro")
@permission_required("parties_manage")
def save_party():
    p_name = request.form.get("party_name").strip()
    mobile = request.form.get("mobile").strip()
    address = request.form.get("address").strip()
    
    conn = get_db()
    max_id = conn.execute("SELECT COALESCE(MAX(id),0) as m FROM parties").fetchone()["m"]
    p_code = f"SUP-{1001 + max_id}"
    try:
        conn.execute("INSERT INTO parties (party_code, party_name, mobile, address) VALUES (?,?,?,?)", (p_code, p_name, mobile, address))
        conn.commit()
    except:
        pass # যদি একই নামের সাপ্লায়ার আগে থাকে
    finally:
        conn.close()
    return redirect(url_for("party"))

@app.route("/delete_party/<int:pid>")
@plan_required("pro")
@permission_required("parties_manage")
def delete_party(pid):
    conn = get_db()
    conn.execute("DELETE FROM parties WHERE id=?", (pid,))
    conn.commit(); conn.close()
    return redirect(url_for("party"))

@app.route("/party_ledger/<party_name>", methods=["GET", "POST"])
@plan_required("pro")
@permission_required("parties_manage")
def party_ledger(party_name):
    conn = get_db()
    party = conn.execute("SELECT * FROM parties WHERE party_name=?", (party_name,)).fetchone()
    if not party:
        conn.close(); return redirect(url_for("party"))

    start_date = request.form.get("start_date") if request.method == "POST" else None
    end_date = request.form.get("end_date") if request.method == "POST" else None
    search_pur = request.form.get("search_pur") if request.method == "POST" else None

    query = "SELECT * FROM purchases WHERE party_name=?"
    params = [party_name]

    # Date Filter Logic
    if start_date and end_date:
        query += " AND date(date) BETWEEN ? AND ?"
        params.extend([start_date, end_date])
        
    # Search Specific Bill Logic
    if search_pur:
        query += " AND pur_no LIKE ?"
        params.append(f"%{search_pur}%")

    query += " ORDER BY id DESC"
    purchases = conn.execute(query, params).fetchall()
    
    # Total calculation
    total_bought = conn.execute("SELECT COALESCE(SUM(total_cost),0) as t FROM purchases WHERE party_name=?", (party_name,)).fetchone()["t"]
    total_paid = conn.execute("SELECT COALESCE(SUM(paid_amount),0) as t FROM purchases WHERE party_name=?", (party_name,)).fetchone()["t"]
    total_due = conn.execute("SELECT COALESCE(SUM(due_amount),0) as t FROM purchases WHERE party_name=?", (party_name,)).fetchone()["t"]

    searched_pur_details = None
    specific_items = []
    if search_pur:
        searched_pur_details = conn.execute("SELECT * FROM purchases WHERE pur_no=? AND party_name=?", (search_pur, party_name)).fetchone()
        if searched_pur_details:
            specific_items = conn.execute("SELECT * FROM purchase_items WHERE pur_no=?", (search_pur,)).fetchall()

    conn.close()
    return render_template("party_ledger.html", party=party, purchases=purchases, total_bought=total_bought, total_paid=total_paid, total_due=total_due, start_date=start_date, end_date=end_date, search_pur=search_pur, searched_pur_details=searched_pur_details, specific_items=specific_items)

# =================  7. SETTINGS, BACKUP & EXTRAS =================
@app.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    conn = get_db()
    if request.method == "POST":
        new_name = request.form.get("shop_name"); new_pass = request.form.get("new_password")
        new_logo = request.form.get("current_logo"); terms = request.form.get("terms_conditions")
        inv_start = request.form.get("invoice_start_no")
        pur_start = request.form.get("purchase_start_no")
        sec_q = request.form.get("sec_q"); sec_a = request.form.get("sec_a")
        
        file = request.files.get("logo_file")
        if file and file.filename != '':
            filename = secure_filename(file.filename)
            # --- নতুন সিকিউরিটি চেকিং ---
            if not filename.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')):
                return redirect(url_for("settings", msg=" Error: Only image files are allowed!"))
            # -----------------------------
            filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            file.save(filepath)
            new_logo = f"/static/uploads/{filename}"
        
        #  FIX: purchase_start_no ডাটাবেসে সেভ করা হচ্ছে
        conn.execute("UPDATE settings SET shop_name=?, logo_url=?, terms_conditions=?, invoice_start_no=?, purchase_start_no=? WHERE id=1", (new_name, new_logo, terms, inv_start, pur_start))
        
        if new_pass: conn.execute("UPDATE users SET password=? WHERE username='admin'", (hash_password(new_pass),))
        if sec_q and sec_a: conn.execute("UPDATE users SET sec_q=?, sec_a=? WHERE username='admin'", (sec_q, hash_password(sec_a)))
            
        conn.commit(); conn.close(); return redirect(url_for("settings", success="1"))
        
    current_settings = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
    admin_data = conn.execute("SELECT sec_q FROM users WHERE username='admin'").fetchone()
    order_sources = conn.execute("SELECT * FROM order_sources").fetchall()
    delivery_areas = conn.execute("SELECT * FROM delivery_areas").fetchall()
    couriers_list = conn.execute("SELECT * FROM couriers").fetchall()
    role_users = conn.execute("SELECT * FROM users ORDER BY role").fetchall()
    all_perms = conn.execute("SELECT * FROM user_permissions").fetchall()

    # Opening Balance Snapshot (settings পেজে দেখানোর জন্য)
    _stock_info  = conn.execute("SELECT COALESCE(SUM(stock * buy_price), 0) as val FROM products").fetchone()
    _wallets     = conn.execute("SELECT balance FROM wallets").fetchall()
    _couriers    = conn.execute("SELECT balance FROM couriers").fetchall()
    _party_due   = conn.execute("SELECT COALESCE(SUM(due_amount), 0) as t FROM purchases").fetchone()['t']
    _bank_loan   = conn.execute("SELECT COALESCE(SUM(remaining), 0) as t FROM bank_loans").fetchone()['t']
    _total_wallet  = sum(w['balance'] for w in _wallets)
    _total_courier = sum(c['balance'] for c in _couriers)
    _net_worth     = (_total_wallet + _total_courier + (_stock_info['val'] or 0)) - (_party_due + _bank_loan)

    conn.close()

    role_perm_map = {}
    for p in all_perms:
        role_perm_map.setdefault(p['username'], []).append(p['permission'])

    ROLE_MODULES = [
        ("sales", "Sales / Invoice"), ("purchase", "Purchase"),
        ("inventory", "Inventory / Products"), ("expenses", "Expenses"),
        ("reports", "Reports"), ("delivery", "Delivery"),
        ("return_exchange", "Return & Exchange"), ("parties", "Parties"),
        ("settings", "Settings"),
    ]

    return render_template("settings.html",
        settings=current_settings, admin=admin_data,
        order_sources=order_sources, delivery_areas=delivery_areas,
        couriers_list=couriers_list,
        role_users=role_users, role_perm_map=role_perm_map,
        role_modules=ROLE_MODULES,
        role_msg=request.args.get('role_msg', ''),
        opening_stock_val=_stock_info['val'] or 0,
        opening_wallet=_total_wallet,
        opening_party_due=_party_due,
        opening_net_worth=_net_worth)
@app.route("/settings/reconnect_server", methods=["POST"])
@admin_required
def reconnect_server():
    conn = get_db()
    st = conn.execute("SELECT * FROM settings WHERE id=1").fetchone()
    inst_id = st['installation_id'] if 'installation_id' in st.keys() and st['installation_id'] else request.host
    is_valid, reason, fetched_plan = verify_with_master(st['license_key'], inst_id)
    
    today_str = date.today().isoformat()
    if is_valid:
        new_hash = generate_license_hash(today_str, 'Active', 'None')
        conn.execute("UPDATE settings SET last_checked=?, license_status='Active', grace_start_date=NULL, license_hash=?, plan=? WHERE id=1", (today_str, new_hash, fetched_plan or 'free'))
        msg = " সার্ভারের সাথে সফলভাবে কানেক্ট হয়েছে এবং লাইসেন্স অ্যাক্টিভ!"
    else:
        g_start = today_str if not st['grace_start_date'] else st['grace_start_date']
        new_hash = generate_license_hash(today_str, 'Grace', g_start)
        conn.execute("UPDATE settings SET last_checked=?, license_status='Grace', grace_start_date=?, license_hash=? WHERE id=1", (today_str, g_start, new_hash))
        msg = f" কানেকশন ফেইলড! কারণ: {reason}"
        
    conn.commit(); conn.close()
    return redirect(url_for('settings', msg=msg))

@app.route("/settings/update_license", methods=["POST"])
@admin_required
def update_license():
    new_key = request.form.get("new_license_key").strip()
    conn = get_db()
    # ডাটাবেসে নতুন কী বসিয়ে last_checked গতকালের ডেট করে দিচ্ছি, যাতে সফটওয়্যার বাধ্য হয় সার্ভার চেক করতে!
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    conn.execute("UPDATE settings SET license_key=?, last_checked=? WHERE id=1", (new_key, yesterday))
    conn.commit(); conn.close()
    return redirect(url_for('settings', msg=" নতুন লাইসেন্স বসানো হয়েছে! সিস্টেম এখন ভেরিফাই করছে..."))
@app.route("/backup/download")
@admin_required
def backup_download():
    db_path = os.path.join(DATA_DIR, "erp_database_new.db")
    if os.path.exists(db_path):
        log_action("SYSTEM_BACKUP", "Database Downloaded")
        return send_file(db_path, as_attachment=True, download_name=f"PaglaERP_Backup_{date.today().isoformat()}.db")
    return "Database not found!", 404

@app.route("/backup/restore", methods=["POST"])
@admin_required
def backup_restore():
    file = request.files.get("backup_file")
    if file and file.filename.endswith('.db'):
        db_path = os.path.join(DATA_DIR, "erp_database_new.db")
        backup_dir = os.path.join(DATA_DIR, "auto_backups")
        os.makedirs(backup_dir, exist_ok=True)
        
        # বর্তমান ডাটাবেস অটো-ব্যাকআপ রাখা হচ্ছে (নিরাপত্তার জন্য)
        if os.path.exists(db_path):
            shutil.copy(db_path, os.path.join(backup_dir, f"auto_backup_before_restore_{secrets.token_hex(4)}.db"))
        
        file.save(db_path)
        log_action("SYSTEM_RESTORE", "Database Restored from uploaded file")
        return redirect(url_for("settings", msg="ডেটাবেস সফলভাবে রিস্টোর হয়েছে!"))
    return redirect(url_for("settings", msg="ভুল ফাইল! শুধুমাত্র .db ফাইল আপলোড করুন।"))

@app.route("/settings/add_order_source", methods=["POST"])
@admin_required
def add_order_source():
    name = request.form.get("name", "").strip()
    if name:
        conn = get_db()
        try: conn.execute("INSERT INTO order_sources (name) VALUES (?)", (name,)); conn.commit()
        except: pass
        conn.close()
    return redirect(url_for("settings"))

@app.route("/settings/delete_order_source/<int:sid>", methods=["POST"])
@admin_required
def delete_order_source(sid):
    conn = get_db(); conn.execute("DELETE FROM order_sources WHERE id=?", (sid,)); conn.commit(); conn.close()
    return redirect(url_for("settings"))

@app.route("/settings/add_delivery_area", methods=["POST"])
@admin_required
def add_delivery_area():
    name = request.form.get("name"); charge = request.form.get("default_charge", 60)
    conn = get_db()
    try: conn.execute("INSERT INTO delivery_areas (name, default_charge) VALUES (?,?)", (name, charge)); conn.commit()
    except: pass
    conn.close(); return redirect(url_for("settings"))

@app.route("/settings/delete_delivery_area/<int:aid>", methods=["POST"])
@admin_required
def delete_delivery_area(aid):
    conn = get_db(); conn.execute("DELETE FROM delivery_areas WHERE id=?", (aid,)); conn.commit(); conn.close()
    return redirect(url_for("settings"))

# =================  9. ADVANCED FINANCIAL REPORTING =================
@app.route("/financial_report")
@plan_required("premium")
@permission_required("reports_view")
def financial_report():
    conn = get_db()
    today = date.today()
    month_str = today.strftime('%Y-%m')
    year_str = today.strftime('%Y') # [নতুন] এই বছরের জন্য
    
    # ১. ডেট ফিল্টার হ্যান্ডলিং (ডিফল্ট: চলতি মাস)
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    
    from datetime import timedelta
    first_day_this_month = today.replace(day=1)
    last_day_last_month = first_day_this_month - timedelta(days=1)
    first_day_last_month = last_day_last_month.replace(day=1)
    
    last_month_start = first_day_last_month.isoformat()
    last_month_end = last_day_last_month.isoformat()
    
    if not start_date or not end_date:
        start_date = first_day_this_month.isoformat()
        end_date = today.isoformat()

    date_q = " AND date(date) BETWEEN ? AND ?"
    date_q_s = " AND date(s.date) BETWEEN ? AND ?"
    params = [start_date, end_date]

    # ২. বেসিক কেপিআই (KPI) ক্যালকুলেশন
    today_rev = conn.execute("SELECT COALESCE(SUM(sale_revenue),0) as t FROM sales WHERE date(date)=? AND status != 'Cancelled'", (today.isoformat(),)).fetchone()['t']
    today_cogs = conn.execute("SELECT COALESCE(SUM(cogs_total),0) as t FROM sale_items si JOIN sales s ON si.invoice_no=s.invoice_no WHERE date(s.date)=? AND s.status != 'Cancelled'", (today.isoformat(),)).fetchone()['t']
    today_exp = conn.execute("SELECT COALESCE(SUM(amount),0) as t FROM expenses WHERE date(date)=?", (today.isoformat(),)).fetchone()['t']
    today_orders = conn.execute("SELECT COUNT(*) as c FROM sales WHERE date(date)=? AND status != 'Cancelled'", (today.isoformat(),)).fetchone()['c']
    
    month_rev = conn.execute("SELECT COALESCE(SUM(sale_revenue),0) as t FROM sales WHERE strftime('%Y-%m', date)=? AND status != 'Cancelled'", (month_str,)).fetchone()['t']
    month_cogs = conn.execute("SELECT COALESCE(SUM(cogs_total),0) as t FROM sale_items si JOIN sales s ON si.invoice_no=s.invoice_no WHERE strftime('%Y-%m', s.date)=? AND s.status != 'Cancelled'", (month_str,)).fetchone()['t']
    month_exp = conn.execute("SELECT COALESCE(SUM(amount),0) as t FROM expenses WHERE strftime('%Y-%m', date)=?", (month_str,)).fetchone()['t']
    month_dmg = conn.execute("SELECT COALESCE(SUM(loss_amount),0) as t FROM damage_logs WHERE strftime('%Y-%m', date)=?", (month_str,)).fetchone()['t']
    month_orders = conn.execute("SELECT COUNT(*) as c FROM sales WHERE strftime('%Y-%m', date)=? AND status != 'Cancelled'", (month_str,)).fetchone()['c']

    # [FIX] ৩. এই বছরের মোট লাভ ক্যালকুলেশন (যা আগে ০ ছিল)
    year_rev = conn.execute("SELECT COALESCE(SUM(sale_revenue),0) as t FROM sales WHERE strftime('%Y', date)=? AND status != 'Cancelled'", (year_str,)).fetchone()['t']
    year_cogs = conn.execute("SELECT COALESCE(SUM(cogs_total),0) as t FROM sale_items si JOIN sales s ON si.invoice_no=s.invoice_no WHERE strftime('%Y', s.date)=? AND s.status != 'Cancelled'", (year_str,)).fetchone()['t']
    year_exp = conn.execute("SELECT COALESCE(SUM(amount),0) as t FROM expenses WHERE strftime('%Y', date)=?", (year_str,)).fetchone()['t']
    year_dmg = conn.execute("SELECT COALESCE(SUM(loss_amount),0) as t FROM damage_logs WHERE strftime('%Y', date)=?", (year_str,)).fetchone()['t']
    year_profit = year_rev - year_cogs - year_exp - year_dmg

    # ৪. ফিল্টার অনুযায়ী আয়-ব্যয়
    filt_rev = conn.execute(f"SELECT COALESCE(SUM(sale_revenue),0) as t FROM sales WHERE status != 'Cancelled' {date_q}", params).fetchone()['t']
    filt_cogs = conn.execute(f"SELECT COALESCE(SUM(si.cogs_total),0) as t FROM sale_items si JOIN sales s ON si.invoice_no=s.invoice_no WHERE s.status != 'Cancelled' {date_q_s}", params).fetchone()['t']
    filt_exp = conn.execute(f"SELECT COALESCE(SUM(amount),0) as t FROM expenses WHERE 1=1 {date_q}", params).fetchone()['t']
    filt_dmg = conn.execute(f"SELECT COALESCE(SUM(loss_amount),0) as t FROM damage_logs WHERE 1=1 {date_q}", params).fetchone()['t']

    # ৫. এসেট ও লাইবিলিটি
    wallets = conn.execute("SELECT * FROM wallets").fetchall()
    total_wallet = sum(w['balance'] for w in wallets)
    couriers = conn.execute("SELECT * FROM couriers").fetchall()
    total_courier = sum(c['balance'] for c in couriers)
    stock_info = conn.execute("SELECT COUNT(*) as cnt, SUM(stock * buy_price) as val FROM products").fetchone()
    party_due = conn.execute("SELECT COALESCE(SUM(due_amount),0) as t FROM purchases").fetchone()['t']
    bank_loan = conn.execute("SELECT COALESCE(SUM(remaining),0) as t FROM bank_loans").fetchone()['t']
    # Customer receivable (আমাদের কাছে কাস্টমার পাওনা) — asset হিসেবে যোগ হবে
    customer_due = conn.execute("SELECT COALESCE(SUM(CASE WHEN courier_source != 'Shop Pickup' THEN (net_payable - courier_charge) ELSE net_payable END - COALESCE(paid_amount,0)),0) as t FROM sales WHERE status='Processing'").fetchone()['t']
    net_worth = (total_wallet + total_courier + (stock_info['val'] or 0) + customer_due) - (party_due + bank_loan)

    # ৬. টপ প্রোডাক্ট ও জেলা
    top_prods = conn.execute(f"SELECT item_name, SUM(qty) as total_qty, SUM(total) as total_rev FROM sale_items si JOIN sales s ON si.invoice_no=s.invoice_no WHERE s.status != 'Cancelled' {date_q_s} GROUP BY item_name ORDER BY total_rev DESC LIMIT 5", params).fetchall()
    dist_stats = conn.execute(f"SELECT district, COUNT(*) as orders, SUM(net_payable) as revenue FROM sales WHERE status != 'Cancelled' AND district != '' AND district IS NOT NULL {date_q} GROUP BY district COLLATE NOCASE ORDER BY orders DESC LIMIT 5", params).fetchall()

    # [FIX] ৭. চার্ট ডাটা (গ্রাফের ডেট লজিক ঠিক করা হয়েছে)
    monthly_data = []
    for i in range(5, -1, -1):
        m_date = today.replace(day=1)
        for _ in range(i):
            m_date = (m_date - timedelta(days=1)).replace(day=1)
        m = m_date.strftime('%Y-%m')
        
        r = conn.execute("SELECT COALESCE(SUM(sale_revenue),0) as t FROM sales WHERE strftime('%Y-%m', date)=? AND status != 'Cancelled'", (m,)).fetchone()['t']
        c = conn.execute("SELECT COALESCE(SUM(cogs_total),0) as t FROM sale_items si JOIN sales s ON si.invoice_no=s.invoice_no WHERE strftime('%Y-%m', s.date)=? AND s.status != 'Cancelled'", (m,)).fetchone()['t']
        e = conn.execute("SELECT COALESCE(SUM(amount),0) as t FROM expenses WHERE strftime('%Y-%m', date)=?", (m,)).fetchone()['t']
        monthly_data.append({'mth': m, 'rev': int(r), 'cogs': int(c), 'profit': int(r - c - e)})

    due_count = conn.execute("SELECT COUNT(*) as c FROM sales WHERE status='Processing'").fetchone()['c']
    conn.close()

    return render_template("financial_report.html", 
        today=today, today_rev=today_rev, today_orders=today_orders, today_profit=today_rev-today_cogs-today_exp,
        month_rev=month_rev, month_orders=month_orders, month_cogs=month_cogs, month_expense=month_exp, month_damage=month_dmg, month_profit=month_rev-month_cogs-month_exp-month_dmg,
        year_profit=year_profit, 
        net_worth=net_worth, total_wallet=total_wallet, courier_balance=total_courier, stock_val=stock_info['val'] or 0, stock_cnt=stock_info['cnt'],
        nagad_muldhon=total_wallet, bikriyo_muldhon=filt_cogs, 
        party_due=party_due, bank_loan=bank_loan, due_count=due_count,
        filt_revenue=filt_rev, filt_cogs=filt_cogs, filt_expense=filt_exp, filt_damage=filt_dmg, filt_gross=filt_rev-filt_cogs, filt_profit=filt_rev-filt_cogs-filt_exp-filt_dmg,
        wallets=wallets, couriers=couriers, top_products=top_prods, district_detail=dist_stats, monthly_data=monthly_data,
        start_date=start_date, end_date=end_date, last_month_start=last_month_start, last_month_end=last_month_end)
# =================  PURCHASE HISTORY & PRINT =================
@app.route("/purchase_history")
@permission_required("purchase_view")
def purchase_history():
    conn = get_db()
    search = request.args.get('search', '').strip()
    if search:
        purchases = conn.execute("SELECT * FROM purchases WHERE pur_no LIKE ? OR memo_no LIKE ? OR party_name LIKE ? ORDER BY id DESC LIMIT 100",
                                 (f"%{search}%", f"%{search}%", f"%{search}%")).fetchall()
    else:
        purchases = conn.execute("SELECT * FROM purchases ORDER BY id DESC LIMIT 100").fetchall()
    conn.close()
    return render_template("purchase_history.html", purchases=purchases, search=search)

@app.route("/print_purchase/<pur_no>")
@permission_required("purchase_view")
def print_purchase(pur_no):
    conn = get_db()
    purchase = conn.execute("SELECT * FROM purchases WHERE pur_no=?", (pur_no,)).fetchone()
    items = conn.execute("SELECT * FROM purchase_items WHERE pur_no=?", (pur_no,)).fetchall()
    conn.close()
    return render_template("purchase_print.html", purchase=purchase, items=items)
# =================  DELIVERY & COURIER SYSTEM =================
@app.route("/delivery_queue")
@plan_required("pro")
@permission_required("delivery_manage")
def delivery_queue():
    conn = get_db()
    filter_date = request.args.get('date', date.today().isoformat())
    search_q = request.args.get('search_q', '').strip()
    
    base_query = "SELECT dq.*, s.mobile, s.address, s.thana, s.district, s.net_payable, s.paid_amount FROM delivery_queue dq JOIN sales s ON dq.invoice_no=s.invoice_no WHERE "
    params = []
    
    if search_q:
        base_query += "(s.mobile LIKE ? OR dq.tracking_id LIKE ? OR dq.courier_order_id LIKE ? OR dq.invoice_no LIKE ? OR s.customer_name LIKE ?)"
        params.extend([f"%{search_q}%", f"%{search_q}%", f"%{search_q}%", f"%{search_q}%", f"%{search_q}%"])
    else:
        if filter_date == 'yesterday':
            date_val = (date.today() - timedelta(days=1)).isoformat()
            date_filter = f"date(s.date)='{date_val}'"
        elif filter_date == 'last_week':
            start_val = (date.today() - timedelta(days=7)).isoformat()
            end_val = date.today().isoformat()
            date_filter = f"date(s.date) BETWEEN '{start_val}' AND '{end_val}'"
        else:
            date_filter = f"date(s.date)='{filter_date}'"

    if search_q:
        pending_raw = conn.execute(base_query + " AND dq.status='Pending' ORDER BY dq.id DESC", params).fetchall()
        ready_raw = conn.execute(base_query + " AND dq.status='Confirmed' ORDER BY dq.id DESC", params).fetchall()
        packaging_raw = conn.execute(base_query + " AND dq.status='Shipped' ORDER BY dq.id DESC", params).fetchall()
    else:
        pending_raw = conn.execute("SELECT dq.*, s.mobile, s.address, s.thana, s.district, s.net_payable, s.paid_amount FROM delivery_queue dq JOIN sales s ON dq.invoice_no=s.invoice_no WHERE dq.status='Pending' ORDER BY dq.id DESC").fetchall()
        #  FIX: date_filter সরানো হয়েছে — কালকের order আজকে confirm করলেও দেখাবে
        ready_raw = conn.execute("SELECT dq.*, s.mobile, s.address, s.thana, s.district, s.net_payable, s.paid_amount FROM delivery_queue dq JOIN sales s ON dq.invoice_no=s.invoice_no WHERE dq.status='Confirmed' ORDER BY dq.id DESC").fetchall()
        packaging_raw = conn.execute("SELECT dq.*, s.mobile, s.address, s.thana, s.district, s.net_payable, s.paid_amount FROM delivery_queue dq JOIN sales s ON dq.invoice_no=s.invoice_no WHERE dq.status='Shipped' AND COALESCE(dq.label_printed,0)=0 AND COALESCE(dq.checklist_printed,0)=0 ORDER BY dq.id DESC").fetchall()
    
    deliveries = []
    for d in pending_raw + ready_raw + packaging_raw:
        d_dict = dict(d)
        items = conn.execute("""
            SELECT si.item_code, si.item_name, si.qty, 
                   COALESCE(p.image_url, '') as image_url, 
                   COALESCE(p.color, '') as color, 
                   COALESCE(p.size, '') as size
            FROM sale_items si 
            LEFT JOIN products p ON si.item_code = p.item_code 
            WHERE si.invoice_no=?
        """, (d['invoice_no'],)).fetchall()
        
        order_items_list = []
        items_html_parts = []
        
        for i in items:
            i_dict = dict(i)
            order_items_list.append(i_dict)
            
            # ছবি আলাদা ও সুন্দর বক্সের মধ্যে রাখা হলো
            img_tag = f"<img src='{i_dict['image_url']}' style='width:90px; height:90px; object-fit:cover; border-radius:8px; border:1px solid #ddd;'>" if i_dict['image_url'] else "<div style='width:90px;height:90px;background:#f5f5f5;border-radius:8px;display:flex;flex-direction:column;align-items:center;justify-content:center;border:1px solid #ddd;color:#888;font-size:12px;'><i class='fas fa-image fa-2x mb-1'></i>No Image</div>"
            
            # কালার এবং সাইজ সুন্দরভাবে সাজানো
            details = []
            if i_dict['color']: details.append(f"Color: {i_dict['color']}")
            if i_dict['size']: details.append(f"Size: {i_dict['size']}")
            details_str = " | ".join(details)
            details_html = f"<div class='d-inline-block bg-danger text-white fw-bold mt-2 px-3 py-1 rounded-pill' style='font-size:13px;'>{details_str}</div>" if details else ""
            
            # কমপ্যাক্ট কিন্তু একদম ক্লিয়ার ডিজাইন
            item_html = f"""
            <div class='d-flex align-items-center mb-2 bg-light p-2 rounded-3 border w-100'>
                <div class='me-3 text-center'>
                    {img_tag}
                </div>
                <div style='flex-grow:1; text-align:left;'>
                    <div class='fw-bold text-dark' style='font-size:18px; line-height:1.2; margin-bottom:4px;'>{i_dict['item_name']}</div>
                    <div class='text-secondary fw-bold' style='font-size:14px; margin-bottom:4px;'>Code: {i_dict['item_code']}</div>
                    <span class='badge bg-dark fs-6'>Qty: {i_dict['qty']}</span><br>
                    {details_html}
                </div>
            </div>
            """
            items_html_parts.append(item_html)
            
        d_dict['order_items'] = order_items_list
        d_dict['items_str'] = ", ".join([f"{i['item_name']} (x{i['qty']})" for i in items])
        d_dict['items_html'] = "".join(items_html_parts)
        deliveries.append(d_dict)
        
    today_str = date.today().isoformat()
    today_batches = conn.execute(
        "SELECT id, total_orders, created_at FROM packaging_batches WHERE batch_date=? ORDER BY id DESC",
        (today_str,)
    ).fetchall()
    today_batches = [dict(b) for b in today_batches]
    
    conn.close()
    return render_template("delivery_queue.html", deliveries=deliveries, filter_date=filter_date,
                           today_batches=today_batches)

@app.route("/mark_packaged", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def mark_packaged():
    inv = request.form.get("invoice_no")
    conn = get_db()
    conn.execute("UPDATE delivery_queue SET status='Shipped' WHERE invoice_no=?", (inv,))
    conn.commit(); conn.close()
    log_action("PARCEL_PACKAGED", "Parcel Printed & Shipped", f"Invoice: {inv}")
    return jsonify({"status": "success"})

@app.route("/bulk_mark_packaged", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def bulk_mark_packaged():
    invoices = json.loads(request.form.get("invoices", "[]"))
    conn = get_db()
    for inv in invoices:
        conn.execute("UPDATE delivery_queue SET status='Shipped' WHERE invoice_no=?", (inv,))
    conn.commit(); conn.close()
    log_action("BULK_PARCEL_PACKAGED", "Bulk Parcels Printed & Shipped", f"Total: {len(invoices)}")
    return jsonify({"status": "success"})

@app.route("/confirm_delivery_order", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def confirm_delivery_order():
    inv = request.form.get("invoice_no")
    conn = get_db()
    # অর্ডার কনফার্ম হলে স্ট্যাটাস 'Confirmed' হয়ে যাবে
    conn.execute("UPDATE delivery_queue SET status='Confirmed' WHERE invoice_no=?", (inv,))
    conn.commit()
    conn.close()
    log_action("ORDER_CONFIRMED", "Order Confirmed via Call", f"Invoice: {inv}")
    return redirect(url_for("delivery_queue"))

@app.route("/mark_parcel_ready", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def mark_parcel_ready():
    inv = request.form.get("invoice_no")
    conn = get_db()
    # প্রিন্ট করার পর এই রাউট হিট হলে পার্সেল রেডি (Shipped) হয়ে যাবে
    conn.execute("UPDATE delivery_queue SET status='Shipped' WHERE invoice_no=?", (inv,))
    conn.commit(); conn.close()
    log_action("PARCEL_READY", "Parcel Printed & Ready", f"Invoice: {inv}")
    return redirect(url_for("delivery_queue"))
@app.route("/api/verify_steadfast_order", methods=["POST"])
@permission_required("delivery_manage")
def verify_steadfast_order():
    order_id = request.form.get("courier_order_id", "").strip()
    tracking_id = request.form.get("tracking_id", "").strip()
    
    if not order_id and not tracking_id:
        return jsonify({"status": "error", "message": "Order ID বা Tracking ID দিন!"})
    
    conn = get_db()
    fresh = conn.execute("SELECT api_key, api_secret FROM couriers WHERE LOWER(name)='steadfast'").fetchone()
    conn.close()
    
    if not fresh or not fresh['api_key'] or not fresh['api_secret']:
        return jsonify({"status": "error", "message": "Steadfast API Key সেট নেই!"})
    
    headers = {
        "Api-Key": fresh['api_key'].strip(),
        "Secret-Key": fresh['api_secret'].strip(),
        "Content-Type": "application/json"
    }
    
    try:
        # Order ID দিয়ে চেক করো
        if order_id:
            url = f"https://portal.packzy.com/api/v1/status/by-cid/{order_id}"
        else:
            url = f"https://portal.packzy.com/api/v1/status/by-trackingcode/{tracking_id}"
        
        response = requests.get(url, headers=headers, timeout=10)
        
        if response.status_code == 200:
            data = response.json()
            if data.get("status") == 200:
                consignment = data.get("consignment", {})
                return jsonify({
                    "status": "success",
                    "message": " Order টি Steadfast এ পাওয়া গেছে!",
                 "details": {
                        "recipient": consignment.get("recipient_name", "N/A"),
                        "phone": consignment.get("recipient_phone", "N/A"),
                        "address": consignment.get("recipient_address", "N/A"),
                        "cod": consignment.get("cod_amount", 0),
                        "delivery_status": consignment.get("delivery_status", "N/A"),
                        "tracking_code": consignment.get("tracking_code", "N/A"),
                        "consignment_id": consignment.get("consignment_id", "N/A"),
                        "created_at": consignment.get("created_at", "N/A"),
                    }   
                })
            else:
                return jsonify({
                    "status": "error", 
                    "message": f" এই Order ID Steadfast এ নেই! ({data.get('message', 'Not found')})"
                })
        elif response.status_code == 404:
            return jsonify({"status": "error", "message": " এই Order ID Steadfast এ নেই!"})
        else:
            return jsonify({"status": "error", "message": f"Steadfast Error: HTTP {response.status_code}"})
            
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})
@app.route("/update_tracking", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def update_tracking():
    inv = request.form.get("invoice_no")
    c_order_id = request.form.get("courier_order_id")
    trk_id = request.form.get("tracking_id")
    
    conn = get_db()
    # ম্যানুয়াল ট্র্যাকিং এন্ট্রি দিলে এখন Packaging এ যাবে
    conn.execute("UPDATE delivery_queue SET courier_order_id=?, tracking_id=?, status='Shipped' WHERE invoice_no=?", (c_order_id, trk_id, inv))
    conn.commit()
    conn.close()
    log_action("ORDER_TRACKING_ADDED", "Tracking Added", f"Invoice: {inv}, Tracking: {trk_id}")
    return redirect(url_for("delivery_queue"))

@app.route("/cancel_order", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def cancel_order():
    inv = request.form.get("invoice_no")
    refund_wallet = request.form.get("refund_wallet")
    redirect_to = request.form.get("redirect_to", "/delivery_queue")
    
    conn = get_db()
    sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (inv,)).fetchone()
    
    if sale and sale["status"] != "Cancelled":
        # 1. Refund Advance (যদি অ্যাডভান্স থাকে)
        if sale["paid_amount"] > 0 and refund_wallet:
            conn.execute("UPDATE wallets SET balance=balance-? WHERE name=?", (sale["paid_amount"], refund_wallet))
            conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", 
                         ("Withdraw", refund_wallet, sale["paid_amount"], f"Refund Cancelled Order: {inv}"))
        
        # 2. Return Stock
        items = conn.execute("SELECT * FROM sale_items WHERE invoice_no=?", (inv,)).fetchall()
        for it in items:
            if it['item_type'] == 'combo':
                comps = conn.execute("SELECT item_code, qty FROM combo_components WHERE combo_code=?", (it['item_code'],)).fetchall()
                for comp in comps:
                    conn.execute("UPDATE products SET stock=stock+? WHERE item_code=?", (comp['qty']*it['qty'], comp['item_code']))
            else:
                conn.execute("UPDATE products SET stock=stock+? WHERE item_code=?", (it['qty'], it['item_code']))
        
        # 3. Update Status
        conn.execute("UPDATE sales SET status='Cancelled' WHERE invoice_no=?", (inv,))
        conn.execute("UPDATE delivery_queue SET status='Cancelled' WHERE invoice_no=?", (inv,))
    conn.commit()
    conn.close()
    log_action("ORDER_CANCEL", "Order Cancelled", f"Invoice: {inv}")
    return redirect(redirect_to)

@app.route("/delivery_history")
@plan_required("pro")
@permission_required("delivery_manage")
def delivery_history():
    conn = get_db()
    history = conn.execute("""
        SELECT dq.*, s.net_payable, s.paid_amount, s.courier_charge, s.customer_name, s.mobile,
               CASE WHEN s.paid_amount >= s.net_payable THEN 'Paid' ELSE 'Due' END as pay_status
        FROM delivery_queue dq 
        JOIN sales s ON dq.invoice_no = s.invoice_no 
        WHERE dq.status='Shipped' 
        ORDER BY dq.id DESC LIMIT 300
    """).fetchall()
    conn.close()
    return render_template("delivery_history.html", history=history)
# =================  COURIER HUB (ADVANCED) =================
@app.route("/advanced_courier", methods=["GET", "POST"])
@plan_required("pro")
@permission_required("courier_manage")
def advanced_courier():
    conn = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            c_name = request.form.get("courier_name").strip()
            try:
                conn.execute("INSERT INTO couriers (name, balance) VALUES (?, 0)", (c_name,))
                conn.commit()
            except: pass
        elif action == "receive_payment":
            c_name = request.form.get("courier_name")
            amt = float(request.form.get("recv_amount") or 0)
            to_w = request.form.get("to_wallet")
            note = request.form.get("note", "")
            if amt > 0:
                # কুরিয়ার ব্যালেন্স থেকে টাকা কেটে আপনার মেইন ওয়ালেটে যোগ করা হলো
                conn.execute("UPDATE couriers SET balance = balance - ? WHERE name=?", (amt, c_name))
                conn.execute("UPDATE wallets SET balance = balance + ? WHERE name=?", (amt, to_w))
                conn.execute("INSERT INTO courier_payments (courier_name, amount, to_wallet, note) VALUES (?,?,?,?)", (c_name, amt, to_w, note))
                conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", ("Deposit", to_w, amt, f"Courier Payment: {c_name}"))
                conn.commit()
                log_action("COURIER_PAYMENT", "Received Cash", f"Amount: {amt} from {c_name}")
        return redirect(url_for("advanced_courier"))

    couriers = conn.execute("SELECT * FROM couriers").fetchall()
    c_stats = []
    for c in couriers:
        c_dict = dict(c)
        # Pending Parcels Calculation
        pending = conn.execute("SELECT COUNT(*) as cnt, COALESCE(SUM(net_payable - courier_charge),0) as money FROM sales s JOIN delivery_queue dq ON s.invoice_no=dq.invoice_no WHERE s.courier_source=? AND s.status='Processing' AND dq.status='Shipped'", (c["name"],)).fetchone()
        c_dict["pending_count"] = pending["cnt"]
        c_dict["pending_money"] = pending["money"]
        
        # Payment History
        c_dict["history"] = conn.execute("SELECT * FROM courier_payments WHERE courier_name=? ORDER BY id DESC LIMIT 5", (c["name"],)).fetchall()
        c_stats.append(c_dict)

    wallets = conn.execute("SELECT name FROM wallets").fetchall()
    conn.close()
    return render_template("advanced_courier.html", c_stats=c_stats, wallets=wallets)

@app.route("/delete_courier/<int:cid>", methods=["POST"])
@plan_required("pro")
@permission_required("courier_manage")
def delete_courier(cid):
    conn = get_db()
    conn.execute("DELETE FROM couriers WHERE id=?", (cid,))
    conn.commit(); conn.close()
    return redirect(url_for("advanced_courier"))
# =================  CUSTOMER ANALYTICS & HISTORY =================
@app.route("/customers", methods=["GET", "POST"])
@plan_required("premium")
@permission_required("reports_view")
def customers():
    conn = get_db()
    
    filter_type = request.form.get("filter_type", "all")
    start_date = request.form.get("start_date", "")
    end_date = request.form.get("end_date", "")
    
    date_query = ""
    params = []
    
    if start_date and end_date:
        date_query = " AND date(s.date) BETWEEN ? AND ?"
        params.extend([start_date, end_date])
    elif filter_type == "this_month":
        date_query = " AND strftime('%Y-%m', s.date) = strftime('%Y-%m', 'now')"
    elif filter_type == "last_month":
        date_query = " AND strftime('%Y-%m', s.date) = strftime('%Y-%m', 'now', '-1 month')"
    elif filter_type == "last_3_months":
        date_query = " AND s.date >= date('now', '-3 months')"
    elif filter_type == "1_year":
        date_query = " AND s.date >= date('now', '-1 year')"

    # 1. KPI Stats
    stats = conn.execute(f"SELECT COUNT(DISTINCT mobile) as t_cust, AVG(net_payable) as aov, SUM(net_payable) as t_sales FROM sales s WHERE status != 'Cancelled' {date_query}", params).fetchone()
    
    # 2. Category Distribution
    cat_query = f"""
        SELECT COALESCE(p.category, 'General') as cat, SUM(si.qty) as qty, SUM(si.total) as rev 
        FROM sale_items si JOIN sales s ON si.invoice_no = s.invoice_no
        LEFT JOIN products p ON si.item_code = p.item_code 
        WHERE s.status != 'Cancelled' {date_query} GROUP BY cat ORDER BY qty DESC LIMIT 5
    """
    cat_data = conn.execute(cat_query, params).fetchall()
    
    # 3. Regional Performance
    dist_query = f"""
        SELECT s.district, COUNT(s.id) as order_count, SUM(s.net_payable) as rev 
        FROM sales s WHERE s.status != 'Cancelled' AND s.district != '' AND s.district IS NOT NULL {date_query}
        GROUP BY s.district COLLATE NOCASE ORDER BY order_count DESC LIMIT 5
    """
    dist_data = conn.execute(dist_query, params).fetchall()

    # 4. Cross-Dimensional Insights (Top 3 Segments: District + Category + Price)
    cross_query = f"""
        SELECT s.district, COALESCE(p.category, 'General') as cat, AVG(si.price) as avg_price, SUM(si.total) as total_rev
        FROM sale_items si JOIN sales s ON si.invoice_no = s.invoice_no
        LEFT JOIN products p ON si.item_code = p.item_code
        WHERE s.status != 'Cancelled' AND s.district != '' {date_query}
        GROUP BY s.district, cat ORDER BY total_rev DESC LIMIT 3
    """
    cross_data = conn.execute(cross_query, params).fetchall()

    # 5. Customer Table
    query = f"""
        SELECT s.date, s.invoice_no, s.customer_name, s.mobile, s.district, s.courier_source, s.status, s.net_payable, s.paid_amount,
               (SELECT COUNT(*) FROM sales s2 WHERE s2.mobile = s.mobile AND s2.id < s.id AND s2.status != 'Cancelled') as prev_orders
        FROM sales s WHERE 1=1 {date_query} ORDER BY s.id DESC
    """
    customers_data = conn.execute(query, params).fetchall()
    wallets = conn.execute("SELECT name FROM wallets").fetchall()
    conn.close()
    
    return render_template("customers.html", 
                           customers=customers_data, 
                           cat_data=[dict(c) for c in cat_data], 
                           dist_data=[dict(d) for d in dist_data], 
                           stats=dict(stats),
                           cross_data=[dict(c) for c in cross_data],
                           wallets=wallets,
                           filter_type=filter_type,
                           start_date=start_date,
                           end_date=end_date)

# =================  LOAN MANAGEMENT =================
@app.route('/loan_management', methods=['GET', 'POST'])
@plan_required("pro")
@permission_required("expenses_manage")
def loan_management():
    conn = get_db()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'new_loan':
            bank = request.form.get('bank_name')
            duration = int(request.form.get('duration', 1))
            principal = float(request.form.get('loan_amount', 0))
            interest = float(request.form.get('interest_amount', 0))
            wallet = request.form.get('wallet_name')
            note = request.form.get('note', '')
            
            total = principal + interest
            emi = total / duration if duration > 0 else total
            
            conn.execute("INSERT INTO bank_loans (bank_name, principal, interest_rate, duration_months, total_payable, monthly_emi, paid_amount, remaining, note) VALUES (?,?,?,?,?,?,?,?,?)",
                         (bank, principal, interest, duration, total, emi, 0, total, note))
            conn.execute("UPDATE wallets SET balance = balance + ? WHERE name=?", (principal, wallet))
            conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", ("Deposit", wallet, principal, f"Loan Received: {bank}"))
            conn.commit()
            log_action("LOAN_RECEIVED", "New Loan", f"Bank: {bank}, Amount: {principal}")
            
        elif action == 'repay':
            lid = request.form.get('loan_id')
            amt = float(request.form.get('repay_amount', 0))
            wallet = request.form.get('wallet_name')
            
            conn.execute("UPDATE bank_loans SET paid_amount = paid_amount + ?, remaining = remaining - ? WHERE id=?", (amt, amt, lid))
            conn.execute("UPDATE wallets SET balance = balance - ? WHERE name=?", (amt, wallet))
            conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", ("Withdraw", wallet, amt, f"Loan EMI Repayment ID: {lid}"))
            conn.commit()
            log_action("LOAN_REPAID", "EMI Paid", f"Loan ID: {lid}, Amount: {amt}")
            
        return redirect(url_for('loan_management'))
        
    loans = conn.execute("SELECT id, date, bank_name, principal as loan_amount, interest_rate as interest_amount, duration_months as duration, total_payable, monthly_emi, paid_amount, remaining, note FROM bank_loans ORDER BY id DESC").fetchall()
    wallets = conn.execute("SELECT * FROM wallets").fetchall()
    conn.close()
    return render_template("loan_management.html", loans=loans, wallets=wallets)

# =================  SUPPLIER PAYMENT & DUES =================
@app.route('/api/get_party_dues')
def get_party_dues():
    party = request.args.get('party_name')
    conn = get_db()
    dues = conn.execute("SELECT date, pur_no, memo_no, total_cost, paid_amount, due_amount FROM purchases WHERE party_name=? AND due_amount > 0", (party,)).fetchall()
    conn.close()
    return jsonify({'status': 'success', 'dues': [dict(d) for d in dues]})

@app.route('/supplier_payment', methods=['GET', 'POST'])
@plan_required("pro")
@permission_required("parties_manage")
def supplier_payment():
    conn = get_db()
    if request.method == 'POST':
        party = request.form.get('party_name')
        wallet = request.form.get('wallet_used')
        pur_nos = request.form.getlist('pur_no[]')
        pay_amts = request.form.getlist('pay_amount[]')
        
        total_paid = 0
        for i, pno in enumerate(pur_nos):
            amt = float(pay_amts[i] or 0)
            if amt > 0:
                conn.execute("UPDATE purchases SET paid_amount = paid_amount + ?, due_amount = due_amount - ? WHERE pur_no=?", (amt, amt, pno))
                total_paid += amt
        
        if total_paid > 0:
            conn.execute("UPDATE wallets SET balance = balance - ? WHERE name=?", (total_paid, wallet))
            conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", ("Withdraw", wallet, total_paid, f"Supplier Payment: {party}"))
            conn.commit()
            log_action("SUPPLIER_PAYMENT", "Paid Dues", f"Party: {party}, Amount: {total_paid}")
        return redirect(url_for('supplier_payment'))
        
    parties = conn.execute("SELECT * FROM parties").fetchall()
    wallets = conn.execute("SELECT * FROM wallets").fetchall()
    history = conn.execute("SELECT date, party_name, memo_no, payment_method, paid_amount FROM purchases WHERE paid_amount > 0 ORDER BY date DESC LIMIT 100").fetchall()
    conn.close()
    return render_template("supplier_payment.html", parties=parties, wallets=wallets, history=history)

@app.route('/supplier_return', methods=['GET', 'POST'])
@plan_required("pro")
@permission_required("parties_manage")
def supplier_return():
    conn = get_db()
    prefill_party = request.args.get('party', '')
    if request.method == 'POST':
        party = request.form.get('party_name')
        
        #  List Arrays from Frontend
        ret_codes = request.form.getlist('return_item_code[]')
        ret_names = request.form.getlist('return_item_name[]')
        ret_qtys = request.form.getlist('return_qty[]')
        ret_prices = request.form.getlist('return_price[]')
        
        new_codes = request.form.getlist('new_item_code[]')
        new_names = request.form.getlist('new_item_name[]')
        new_qtys = request.form.getlist('new_qty[]')
        new_prices = request.form.getlist('new_price[]')
        new_sells = request.form.getlist('new_sell_price[]')
        
        adjust_type = request.form.get('adjust_type', 'due')
        wallet = request.form.get('wallet_used', '')

        ret_total = 0
        ret_str_list = []
        total_ret_qty = 0
        
        #  Process Multi-Item Returns
        for i in range(len(ret_codes)):
            r_code = ret_codes[i].strip()
            r_name = ret_names[i].strip() if i < len(ret_names) else r_code
            r_qty = int(ret_qtys[i] or 0)
            r_price = float(ret_prices[i] or 0)
            
            if r_code and r_qty > 0:
                conn.execute("UPDATE products SET stock = MAX(0, stock - ?) WHERE item_code=?", (r_qty, r_code))
                ret_total += (r_qty * r_price)
                total_ret_qty += r_qty
                ret_str_list.append(f"{r_code} (x{r_qty})")

        new_total = 0
        new_str_list = []
        total_new_qty = 0
        
        #  Process Multi-Item New Purchases
        for i in range(len(new_codes)):
            n_code = new_codes[i].strip()
            n_name = new_names[i].strip() if i < len(new_names) else n_code
            n_qty = int(new_qtys[i] or 0)
            n_price = float(new_prices[i] or 0)
            n_sell = float(new_sells[i] or 0)
            
            if n_code and n_qty > 0:
                existing = conn.execute("SELECT * FROM products WHERE item_code=?", (n_code,)).fetchone()
                if existing:
                    ns = existing['stock'] + n_qty
                    avg = round(((existing['stock'] * existing['buy_price']) + (n_qty * n_price)) / ns, 2) if ns > 0 else n_price
                    conn.execute("UPDATE products SET stock=?, buy_price=?, sell_price=?, max_sell_price=? WHERE item_code=?", (ns, avg, n_sell, n_sell, n_code))
                else:
                    conn.execute("INSERT INTO products (item_code, item_name, buy_price, sell_price, max_sell_price, stock) VALUES (?,?,?,?,?,?)",
                                 (n_code, n_name, n_price, n_sell, n_sell, n_qty))
                
                new_total += (n_qty * n_price)
                total_new_qty += n_qty
                new_str_list.append(f"{n_code} (x{n_qty})")

        net_diff = new_total - ret_total
        
        #  Handle Cash adjustment
        if adjust_type == 'cash_receive' and net_diff < 0 and wallet:
            conn.execute("UPDATE wallets SET balance = balance + ? WHERE name=?", (abs(net_diff), wallet))
            conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)",
                         ("Deposit", wallet, abs(net_diff), f"Supplier Return Cash: {party}"))
        elif adjust_type == 'cash_pay' and net_diff > 0 and wallet:
            conn.execute("UPDATE wallets SET balance = balance - ? WHERE name=?", (net_diff, wallet))
            conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", ("Withdraw", wallet, net_diff, f"Supplier Return Extra Pay: {party}"))

        ret_item_str = ", ".join(ret_str_list) if ret_str_list else "None"
        new_item_str = ", ".join(new_str_list) if new_str_list else "None"

        conn.execute("INSERT INTO supplier_returns (party_name, return_item, return_qty, new_item, new_qty, cash_adjust, note) VALUES (?,?,?,?,?,?,?)",
                     (party, ret_item_str, total_ret_qty, new_item_str, total_new_qty, net_diff, adjust_type))
        conn.commit(); conn.close()
        log_action("SUPPLIER_RETURN", "Supplier Return (Multi-item)", f"Party: {party}, Net Diff: {net_diff}")
        return redirect(url_for('supplier_return', success="1"))

    products = conn.execute("SELECT * FROM products ORDER BY item_name ASC").fetchall()
    wallets = conn.execute("SELECT name FROM wallets").fetchall()
    history = conn.execute("SELECT * FROM supplier_returns ORDER BY id DESC LIMIT 50").fetchall()
    parties = conn.execute("SELECT party_name FROM parties ORDER BY party_name ASC").fetchall()
    conn.close()
    return render_template("supplier_return.html", prefill_party=prefill_party, products=products, wallets=wallets, history=history, parties=parties)

@app.route("/undo_supplier_return/<int:rid>", methods=["POST"])
@plan_required("pro")
@permission_required("parties_undo")
def undo_supplier_return(rid):
    import re
    conn = get_db()
    ret = conn.execute("SELECT * FROM supplier_returns WHERE id=?", (rid,)).fetchone()
    
    if ret:
        # 1. Reverse Return Item Stock (Regex string parser)
        if ret['return_item'] and ret['return_item'] != 'None':
            matches = re.findall(r'([^,]+)\s*\(x(\d+)\)', ret['return_item'])
            for code, qty in matches:
                conn.execute("UPDATE products SET stock = stock + ? WHERE item_code=?", (int(qty), code.strip()))
        
        # 2. Reverse New Item Stock
        if ret['new_item'] and ret['new_item'] != 'None':
            matches = re.findall(r'([^,]+)\s*\(x(\d+)\)', ret['new_item'])
            for code, qty in matches:
                conn.execute("UPDATE products SET stock = MAX(0, stock - ?) WHERE item_code=?", (int(qty), code.strip()))
            
        # 3. Reverse Cash
        if ret['note'] == 'cash_receive' and ret['cash_adjust'] < 0:
            conn.execute("UPDATE wallets SET balance = balance - ? WHERE name LIKE '%Cash%'", (abs(ret['cash_adjust']),))
        elif ret['note'] == 'cash_pay' and ret['cash_adjust'] > 0:
            conn.execute("UPDATE wallets SET balance = balance + ? WHERE name LIKE '%Cash%'", (ret['cash_adjust'],))
            
        conn.execute("DELETE FROM supplier_returns WHERE id=?", (rid,))
    conn.commit(); conn.close()
    log_action("UNDO_SUPPLIER_RETURN", "Supplier Return Undone", f"Reversed ID: {rid}")
    return redirect(url_for('supplier_return', undo_success="1"))
#  একেবারে শেষে শুধু এই দুই লাইন থাকবে (if এর পর app.run ৪ স্পেস ডানদিকে সরানো থাকবে):
# =================  10. CAPITAL & WALLET MANAGEMENT =================
# =================  10. CAPITAL & WALLET MANAGEMENT =================
@app.route('/capital', methods=['GET', 'POST'])
@admin_required
@plan_required("pro")
def capital():
    conn = get_db()
    if request.method == 'POST':
        action_type = request.form.get('type')
        amt = float(request.form.get('amount') or 0)
        note = request.form.get('note', '')
        
        # Log data gulo ekta variable e save kore rakhchi
        log_event = None
        log_act = None
        log_details = None
        
        if action_type == 'Deposit':
            wallet = request.form.get('wallet_name')
            conn.execute("UPDATE wallets SET balance = balance + ? WHERE name=?", (amt, wallet))
            conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", ("Deposit", wallet, amt, note))
            log_event, log_act, log_details = "CAPITAL_DEPOSIT", "Deposited Money", f"Amount: {amt} into {wallet}"
            
        elif action_type == 'Withdraw':
            wallet = request.form.get('wallet_name')
            conn.execute("UPDATE wallets SET balance = balance - ? WHERE name=?", (amt, wallet))
            conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", ("Withdraw", wallet, amt, note))
            log_event, log_act, log_details = "CAPITAL_WITHDRAW", "Withdrew Money", f"Amount: {amt} from {wallet}"
            
        elif action_type == 'Transfer':
            from_w = request.form.get('from_wallet')
            to_w = request.form.get('to_wallet')
            if from_w and to_w and from_w != to_w:
                conn.execute("UPDATE wallets SET balance = balance - ? WHERE name=?", (amt, from_w))
                conn.execute("UPDATE wallets SET balance = balance + ? WHERE name=?", (amt, to_w))
                conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", ("Transfer Out", from_w, amt, f"To {to_w}: {note}"))
                conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", ("Transfer In", to_w, amt, f"From {from_w}: {note}"))
                log_event, log_act, log_details = "CAPITAL_TRANSFER", "Transferred Money", f"Amount: {amt} from {from_w} to {to_w}"
        
        # 1. Aage Database e save kore lock ta open korlam
        conn.commit()
        
        # 2. Lock open howar pore log save korlam (Ekhon ar hang hobe na)
        if log_event:
            log_action(log_event, log_act, log_details)
            
        return redirect(url_for('capital'))
        
    wallets = conn.execute("SELECT * FROM wallets").fetchall()
    couriers = conn.execute("SELECT * FROM couriers").fetchall()
    total_capital = sum(w['balance'] for w in wallets) + sum(c['balance'] for c in couriers)
    conn.close()
    return render_template("capital.html", wallets=wallets, couriers=couriers, total_capital=total_capital)

@app.route('/add_wallet', methods=['POST'])
@admin_required
def add_wallet():
    w_type = request.form.get('wallet_type')
    w_name = request.form.get('wallet_name')
    full_name = f"{w_name} ({w_type})"
    conn = get_db()
    try:
        conn.execute("INSERT INTO wallets (name, balance) VALUES (?, 0)", (full_name,))
        conn.commit()
    except: pass
    conn.close()
    return redirect(url_for('capital'))

@app.route('/delete_wallet/<int:wid>', methods=['POST'])
@admin_required
def delete_wallet(wid):
    conn = get_db()
    conn.execute("DELETE FROM wallets WHERE id=?", (wid,))
    conn.commit()
    conn.close()
    return redirect(url_for('capital'))

# =================  11. EXPENSES MANAGEMENT =================
@app.route('/expenses', methods=['GET', 'POST'])
@plan_required("pro")
@permission_required("expenses_manage")
def expenses():
    conn = get_db()
    if request.method == 'POST':
        cat = request.form.get('category')
        amt = float(request.form.get('amount') or 0)
        desc = request.form.get('description', '')
        wallet = request.form.get('wallet_used')
        
        conn.execute("INSERT INTO expenses (category, amount, description, wallet_used) VALUES (?,?,?,?)", (cat, amt, desc, wallet))
        conn.execute("UPDATE wallets SET balance = balance - ? WHERE name=?", (amt, wallet))
        conn.execute("INSERT INTO capital_transactions (type, wallet_name, amount, note) VALUES (?,?,?,?)", ("Expense", wallet, amt, f"Expense: {cat}"))
        conn.commit()
        log_action("EXPENSE_ADDED", "Added Expense", f"Amount: {amt}, Category: {cat}")
        return redirect(url_for('expenses'))
        
    expenses_list = conn.execute("SELECT * FROM expenses ORDER BY id DESC LIMIT 150").fetchall()
    wallets = conn.execute("SELECT * FROM wallets").fetchall()
    conn.close()
    return render_template("expenses.html", expenses=expenses_list, wallets=wallets)

# =================  12. DAMAGE & LOST STOCK ENTRY =================
@app.route('/damage_entry', methods=['GET', 'POST'])
@plan_required("pro")
@permission_required("damage_entry")
def damage_entry():
    conn = get_db()
    
    #  ডাটাবেসে username কলাম না থাকলে অটোমেটিক অ্যাড করে নেবে
    try: conn.execute("ALTER TABLE damage_logs ADD COLUMN username TEXT DEFAULT 'System'")
    except Exception: pass  # column already exists — ঠিক আছে
        
    if request.method == 'POST':
        codes = request.form.getlist('item_code[]')
        prices = request.form.getlist('batch_price[]')
        qtys = request.form.getlist('qty[]')
        reasons = request.form.getlist('reason[]')
        current_user = session.get("username", "System")
        
        for i in range(len(codes)):
            code = codes[i].strip()
            if not code: continue
            
            qty = int(qtys[i] or 0)
            price = float(prices[i] or 0)
            reason = reasons[i] if i < len(reasons) else ''
            
            if code and qty > 0:
                prod = conn.execute("SELECT * FROM products WHERE item_code=?", (code,)).fetchone()
                name = prod['item_name'] if prod else code
                loss = price * qty
                
                # ড্যামেজ এন্ট্রি
                conn.execute("INSERT INTO damage_logs (item_code, item_name, qty, loss_amount, reason, username) VALUES (?,?,?,?,?,?)", (code, name, qty, loss, reason, current_user))
                conn.execute("UPDATE products SET stock = MAX(0, stock - ?) WHERE item_code=?", (qty, code))
                record_inventory_movement(conn, code, name, "DAMAGE", qty, price, "DMG-LOSS", reason)
                log_action("DAMAGE_ENTRY", "Damaged Stock", f"Code: {code}, Qty: {qty}, Loss: {loss} by {current_user}")
                
        conn.commit()
        return redirect(url_for('damage_entry'))
        
    #  ADVANCED FILTER & SEARCH LOGIC
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    search_q = request.args.get('search_q', '').strip()
    
    query = "SELECT * FROM damage_logs WHERE 1=1"
    params = []
    
    if start_date and end_date:
        query += " AND date(date) BETWEEN ? AND ?"
        params.extend([start_date, end_date])
        
    if search_q:
        query += " AND (item_name LIKE ? OR item_code LIKE ?)"
        params.extend([f"%{search_q}%", f"%{search_q}%"])
        
    query += " ORDER BY id DESC LIMIT 200"
    
    logs = conn.execute(query, params).fetchall()
    conn.close()
    
    return render_template("damage_entry.html", logs=logs, start_date=start_date, end_date=end_date, search_q=search_q)

# Undo Damage Route (আগের মতই থাকবে)
@app.route('/undo_damage/<int:did>', methods=['POST'])
@plan_required("pro")
@permission_required("damage_undo")
def undo_damage(did):
    conn = get_db()
    log = conn.execute("SELECT * FROM damage_logs WHERE id=?", (did,)).fetchone()
    if log:
        conn.execute("UPDATE products SET stock = stock + ? WHERE item_code=?", (log['qty'], log['item_code']))
        record_inventory_movement(conn, log['item_code'], log['item_name'], "UNDO_DAMAGE", log['qty'], 0, "UNDO-DMG", f"Reversed ID: {did}")
        conn.execute("DELETE FROM damage_logs WHERE id=?", (did,))
        conn.commit()
        log_action("UNDO_DAMAGE", "Damage Undone", f"Reversed ID: {did}, Code: {log['item_code']}")
    conn.close()
    return redirect(url_for('damage_entry', undo_success="1"))

@app.route('/api/get_product_batches')
@admin_required
def get_product_batches():
    code = request.args.get('item_code')
    conn = get_db()
    # আগের পারচেজ হিস্ট্রি থেকে মাল কেনার দাম বের করবে
    batches = conn.execute("SELECT p.date, p.party_name, pi.buy_price FROM purchase_items pi JOIN purchases p ON pi.pur_no = p.pur_no WHERE pi.item_code=? ORDER BY p.id DESC LIMIT 5", (code,)).fetchall()
    
    if not batches:
        prod = conn.execute("SELECT buy_price FROM products WHERE item_code=?", (code,)).fetchone()
        if prod:
            batches = [{'date': date.today().isoformat(), 'party_name': 'Average/Opening', 'buy_price': prod['buy_price']}]
    
    conn.close()
    return jsonify({'status': 'success', 'batches': [dict(b) for b in batches]})
# =================  13. SECURITY LOGS & DAILY ACTIVITY =================
@app.route('/security_log')
@plan_required("premium")
@admin_required
def security_log():
    conn = get_db()
    logs = conn.execute("SELECT * FROM security_log ORDER BY id DESC LIMIT 300").fetchall()
    conn.close()
    return render_template("security_log.html", logs=logs)
# =================  MASTER PRICE & STOCK EDITOR =================
@app.route("/price_editor", methods=["GET", "POST"])
@admin_required
@plan_required("pro")
def price_editor():
    conn = get_db()
    
    if request.method == "POST":
        action = request.form.get("action")
        if action == "product":
            old_code = request.form.get("old_item_code", "").strip()
            new_code = request.form.get("new_item_code", "").strip()
            item_name = request.form.get("item_name", "").strip()
            color = request.form.get("color", "").strip()
            size = request.form.get("size", "").strip()
            stock = int(request.form.get("stock") or 0)
            
            # রেঞ্জ প্রাইস ও ফিক্সড প্রাইস লজিক
            price_mode = request.form.get("price_mode", "fixed")
            if price_mode == "range":
                min_sp = float(request.form.get("min_sell_price") or 0)
                max_sp = float(request.form.get("max_sell_price") or 0)
                sell_p = max_sp  # ডিফল্ট সেল প্রাইস হবে সর্বোচ্চটা
            else:
                sell_p = float(request.form.get("fixed_sell_price") or 0)
                min_sp = sell_p
                max_sp = sell_p
                
            # নতুন ছবি আপলোড হ্যান্ডলিং
            image_url = None
            file = request.files.get("product_image")
            if file and file.filename != '':
                filename = secure_filename(file.filename)
                if filename.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')):
                    save_dir = os.path.join(app.config['UPLOAD_FOLDER'], 'products')
                    os.makedirs(save_dir, exist_ok=True)
                    filepath = os.path.join(save_dir, f"edit_{secrets.token_hex(4)}_{filename}")
                    file.save(filepath)
                    image_url = f"/static/uploads/products/{os.path.basename(filepath)}"
            
            # কোড পরিবর্তন করলে ডুপ্লিকেট চেক
            if old_code != new_code:
                exists = conn.execute("SELECT id FROM products WHERE item_code=?", (new_code,)).fetchone()
                if exists:
                    conn.close()
                    return redirect(url_for('price_editor', error=" এই Item Code টি আগেই অন্য একটি প্রোডাক্টে ব্যবহার করা হয়েছে!"))
            
            # ডাটাবেস আপডেট
            if image_url:
                conn.execute("""
                    UPDATE products 
                    SET item_code=?, item_name=?, color=?, size=?, stock=?, 
                        min_sell_price=?, max_sell_price=?, sell_price=?, image_url=?
                    WHERE item_code=?
                """, (new_code, item_name, color if color else "", size if size else "", stock, min_sp, max_sp, sell_p, image_url, old_code))
            else:
                conn.execute("""
                    UPDATE products 
                    SET item_code=?, item_name=?, color=?, size=?, stock=?, 
                        min_sell_price=?, max_sell_price=?, sell_price=?
                    WHERE item_code=?
                """, (new_code, item_name, color if color else "", size if size else "", stock, min_sp, max_sp, sell_p, old_code))
                
            conn.commit()
            log_action("PRICE_STOCK_EDIT", "Master Product Edited", f"Updated {old_code} -> {new_code}")
            conn.close()
            return redirect(url_for('price_editor', success="1"))
            
    # --- GET Request (তারিখ অনুযায়ী ফিল্টার লজিক) ---
    start_date = request.args.get("start_date", "")
    end_date = request.args.get("end_date", "")
    
    if start_date and end_date:
        query = """
            SELECT DISTINCT p.* FROM products p 
            JOIN purchase_items pi ON p.item_code = pi.item_code 
            JOIN purchases pur ON pi.pur_no = pur.pur_no 
            WHERE date(pur.date) BETWEEN ? AND ?
            ORDER BY p.item_name ASC
        """
        products = conn.execute(query, (start_date, end_date)).fetchall()
    else:
        products = conn.execute("SELECT * FROM products ORDER BY item_name ASC").fetchall()
        
    conn.close()
    return render_template("price_editor.html", products=products, start_date=start_date, end_date=end_date)
@app.route('/daily_activity')
@plan_required("premium")
@permission_required("reports_view")
def daily_activity():
    conn = get_db()
    filter_date = request.args.get('date', date.today().isoformat())
    filter_user = request.args.get('user', 'all')

    sales = conn.execute("SELECT * FROM sales WHERE date(date)=? ORDER BY id DESC", (filter_date,)).fetchall()
    deliveries = conn.execute("SELECT dq.*, s.net_payable FROM delivery_queue dq JOIN sales s ON dq.invoice_no=s.invoice_no WHERE date(s.date)=? AND dq.status='Shipped' ORDER BY dq.id DESC", (filter_date,)).fetchall()
    expenses_list = conn.execute("SELECT * FROM expenses WHERE date(date)=? ORDER BY id DESC", (filter_date,)).fetchall()
    capital_txns = conn.execute("SELECT * FROM capital_transactions WHERE date(date)=? ORDER BY id DESC", (filter_date,)).fetchall()

    if filter_user == 'all':
        sec_logs = conn.execute("SELECT * FROM security_log WHERE date(date)=? ORDER BY id DESC", (filter_date,)).fetchall()
    else:
        sec_logs = conn.execute("SELECT * FROM security_log WHERE date(date)=? AND username=? ORDER BY id DESC", (filter_date, filter_user)).fetchall()

    #  Updated user summary query to track Return, Undo and Edits
    user_summary = conn.execute("""
        SELECT username, COUNT(*) as total_actions,
            SUM(CASE WHEN event_type='INVOICE_CREATE' THEN 1 ELSE 0 END) as orders_created,
            SUM(CASE WHEN event_type='ORDER_SHIPPED' THEN 1 ELSE 0 END) as shipped,
            SUM(CASE WHEN event_type='DUE_COLLECTION' THEN 1 ELSE 0 END) as collections,
            SUM(CASE WHEN event_type='EXPENSE_ADDED' THEN 1 ELSE 0 END) as expenses_added,
            SUM(CASE WHEN event_type IN ('RETURN_ORDER', 'EXCHANGE_ORDER', 'SUPPLIER_RETURN') THEN 1 ELSE 0 END) as returns_exchanges,
            SUM(CASE WHEN event_type IN ('UNDO_RETURN', 'UNDO_EXCHANGE', 'UNDO_SUPPLIER_RETURN') THEN 1 ELSE 0 END) as undos,
            SUM(CASE WHEN event_type IN ('INVOICE_EDIT', 'PURCHASE_EDIT', 'PRICE_STOCK_EDIT') THEN 1 ELSE 0 END) as edits
        FROM security_log WHERE date(date)=? GROUP BY username
    """, (filter_date,)).fetchall()

    users_list = conn.execute("SELECT username, role FROM users").fetchall()
    total_sale_value = sum(s['net_payable'] for s in sales if s['status'] != 'Cancelled')
    total_sale_revenue = sum(s['sale_revenue'] for s in sales if s['status'] != 'Cancelled')
    total_expense_amt = sum(e['amount'] for e in expenses_list)
    total_collection = sum(t['amount'] for t in capital_txns if t['type'] == 'Deposit')
    cancelled_orders = sum(1 for s in sales if s['status'] == 'Cancelled')
    conn.close()

    return render_template("daily_activity.html",
        sales=sales, deliveries=deliveries,
        expenses=expenses_list, capital_txns=capital_txns,
        sec_logs=sec_logs, user_summary=user_summary,
        users_list=users_list, filter_date=filter_date,
        filter_user=filter_user,
        total_sale_value=total_sale_value,
        total_sale_revenue=total_sale_revenue,
        total_expense_amt=total_expense_amt,
        total_collection=total_collection,
        cancelled_orders=cancelled_orders,
        today=filter_date)


# =================  SOFTWARE UPDATE SYSTEM =================
@app.route("/update", methods=["GET", "POST"])
@admin_required
def update_system():
    if request.method == "POST":
        file = request.files.get("update_zip")
        if file and file.filename.endswith('.zip'):
            # Zip file save kora hochche
            zip_path = os.path.join(app.config['UPDATE_FOLDER'], "latest_update.zip")
            file.save(zip_path)
            
            # Zip extract kore current folder-e overwrite kora hochche
            try:
                with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                    # 'static' ar 'templates' filter kore extract kora safe
                    zip_ref.extractall(_STATIC_DIR) 
                
                log_action("SYSTEM_UPDATE", "Software Updated from ZIP")
                return render_template("update.html", success="সফটওয়্যার সফলভাবে আপডেট হয়েছে! সার্ভারটি ম্যানুয়ালি একবার রিস্টার্ট দিন।")
            except Exception as e:
                return render_template("update.html", error=f"আপডেট ব্যর্থ হয়েছে: {str(e)}")
        return render_template("update.html", error="ভুল ফাইল! শুধুমাত্র .zip ফাইল আপলোড করুন।")
    
    return render_template("update.html")

#  Restore route-ti ektu modify kora hoyeche jeno confirm kaj kore



@app.route("/api/get_product_variants")
@admin_required
def get_product_variants():
    base_name = request.args.get("name", "").strip()
    conn = get_db()
    
    #  FIX: buy_price যোগ করা হলো এবং stock > 0 লিমিট তুলে দেওয়া হলো (যাতে 0 স্টকের মালও সাপ্লায়ার থেকে আনা যায়)
    variants = conn.execute("SELECT item_code, item_name, color, size, stock, sell_price, buy_price FROM products WHERE (item_name LIKE ? OR item_code LIKE ?)", (f"%{base_name}%", f"%{base_name}%")).fetchall()
    conn.close()
    
    return jsonify([dict(v) for v in variants])

# =================  SMART INVOICE APIs (Customer & Fraud Check) =================
@app.route("/api/check_customer")
def check_customer():
    mob = request.args.get("mobile")
    if not mob: return jsonify({"status": "new"})
    
    conn = get_db()
    # লোকাল ডাটাবেসে কাস্টমারের আগের রেকর্ড খোঁজা হচ্ছে
    cust = conn.execute("SELECT customer_name, address, district FROM sales WHERE mobile=? AND status != 'Cancelled' ORDER BY id DESC LIMIT 1", (mob,)).fetchone()
    orders = conn.execute("SELECT COUNT(id) as c FROM sales WHERE mobile=? AND status != 'Cancelled'", (mob,)).fetchone()
    conn.close()
    
    if orders and orders['c'] > 0:
        return jsonify({"status": "old", "name": cust["customer_name"], "address": cust["address"], "district": cust["district"], "orders": orders['c']})
    return jsonify({"status": "new"})

@app.route("/api/bdcourier_check")
def bdcourier_check():
    phone = request.args.get("phone")
    conn = get_db()
    st = conn.execute("SELECT bdcourier_api_key FROM settings WHERE id=1").fetchone()
    conn.close()
    
    if not st or not st['bdcourier_api_key']:
        return jsonify({"status": "no_api"})
        
    try:
        # BD Courier আসল API (bdcourier.com)
        url = "https://api.bdcourier.com/courier-check"
        headers = {
            "Authorization": f"Bearer {st['bdcourier_api_key']}",
            "Content-Type": "application/json"
        }
        data = {"phone": phone}
        response = requests.post(url, json=data, headers=headers, timeout=10)
        
        if response.status_code == 200:
            res_json = response.json()
            summary = {}
            if isinstance(res_json, dict) and res_json.get("status") == "success":
                s = res_json.get("data", {}).get("summary", {})
                summary = {
                    "total_parcel": s.get("total_parcel", 0),
                    "success_parcel": s.get("success_parcel", 0),
                    "return_parcel": s.get("cancelled_parcel", 0),
                    "success_rate": s.get("success_ratio", 0),
                }
            return jsonify({"status": "success", "data": summary, "raw": res_json})
        else:
            return jsonify({"status": "error", "msg": f"HTTP {response.status_code}"})
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)})

# =================  SETTINGS API SAVES =================
@app.route("/settings/save_bdcourier", methods=["POST"])
@admin_required
def save_bdcourier():
    api_key = request.form.get("bdcourier_api_key")
    conn = get_db()
    conn.execute("UPDATE settings SET bdcourier_api_key=? WHERE id=1", (api_key,))
    conn.commit(); conn.close()
    return redirect(url_for('settings', msg="BD Courier API Key Saved Successfully!"))

@app.route("/settings/save_whatsapp", methods=["POST"])
@admin_required
def save_whatsapp():
    wa_key = request.form.get("whatsapp_api_key")
    wa_id = request.form.get("whatsapp_phone_id")
    conn = get_db()
    conn.execute("UPDATE settings SET whatsapp_api_key=?, whatsapp_phone_id=? WHERE id=1", (wa_key, wa_id))
    conn.commit(); conn.close()
    return redirect(url_for('settings', msg="WhatsApp Configuration Saved!"))

@app.route("/settings/save_courier_api", methods=["POST"])
@admin_required
def save_courier_api():
    cid = request.form.get("courier_id")
    ctype = request.form.get("api_type")
    ckey = request.form.get("api_key")
    csecret = request.form.get("api_secret", "") #  NEW: Secret Key
    
    conn = get_db()
    # ডাটাবেসে api_secret কলাম না থাকলে অ্যাড করে নেবে
    try: conn.execute("ALTER TABLE couriers ADD COLUMN api_secret TEXT DEFAULT ''")
    except Exception: pass  # column already exists — ঠিক আছে
    
    conn.execute("UPDATE couriers SET api_type=?, api_key=?, api_secret=? WHERE id=?", (ctype, ckey.strip(), csecret.strip(), cid))
    conn.commit(); conn.close()
    return redirect(url_for('settings', msg="Courier API Key & Secret Updated!"))
# =================  15. MASTER CORRECTION EDITOR =================
@app.route("/main_editor", methods=["GET", "POST"])
@admin_required
@plan_required("pro")
def main_editor():
    conn = get_db()
    search_invoice = None
    search_purchase = None
    invoice_data = None
    purchase_data = None
    items_data = []

    if request.method == "POST":
        search_type = request.form.get("search_type")
        search_no = request.form.get("search_no", "").strip()

        if search_type == "invoice" and search_no:
            search_invoice = search_no
            invoice_data = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (search_no,)).fetchone()
            if invoice_data:
                items_data = conn.execute("SELECT * FROM sale_items WHERE invoice_no=?", (search_no,)).fetchall()
                
        elif search_type == "purchase" and search_no:
            search_purchase = search_no
            purchase_data = conn.execute("SELECT * FROM purchases WHERE pur_no=?", (search_no,)).fetchone()
            if purchase_data:
                items_data = conn.execute("SELECT * FROM purchase_items WHERE pur_no=?", (search_no,)).fetchall()

    conn.close()
    return render_template("main_editor.html", 
                           invoice_data=invoice_data, 
                           purchase_data=purchase_data, 
                           items_data=items_data,
                           search_invoice=search_invoice, 
                           search_purchase=search_purchase)
@app.route("/edit_invoice/<inv_no>")
@admin_required
def edit_invoice(inv_no):
    conn = get_db()
    sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (inv_no,)).fetchone()
    if not sale:
        conn.close(); return "Invoice Not Found", 404
        
    items = conn.execute("""
        SELECT si.*, p.image_url 
        FROM sale_items si 
        LEFT JOIN products p ON si.item_code = p.item_code 
        WHERE si.invoice_no=?
    """, (inv_no,)).fetchall()
    prods = conn.execute("SELECT * FROM products WHERE stock > 0 ORDER BY item_name ASC").fetchall()
    
    combo_list = conn.execute("SELECT * FROM combos ORDER BY combo_name ASC").fetchall()
    combos = []
    for c in combo_list:
        comps = conn.execute("SELECT * FROM combo_components WHERE combo_code=?", (c["combo_code"],)).fetchall()
        combos.append({"combo": c, "components": comps})
        
    conn.close()
    
    # invoice.html কেই আমরা edit_mode=True দিয়ে কল করছি
    return render_template("invoice.html", edit_mode=True, invoice=sale, sale_items=items, products=prods, combos=combos)

@app.route("/print_packaging/<inv_no>")
@permission_required("delivery_manage")
def print_packaging(inv_no):
    conn = get_db()
    # শুধু প্যাকেজিং এর জন্য ডাটা টানা হচ্ছে
    dq = conn.execute("SELECT courier_order_id, tracking_id FROM delivery_queue WHERE invoice_no=?", (inv_no,)).fetchone()
    items = conn.execute("""
        SELECT si.*, p.image_url, p.color, p.size 
        FROM sale_items si 
        LEFT JOIN products p ON si.item_code = p.item_code 
        WHERE si.invoice_no=?
    """, (inv_no,)).fetchall()
    conn.close()
    
    return render_template("packaging_print.html", 
                           invoice_no=inv_no, 
                           items=items, 
                           tracking_id=dq['tracking_id'] if dq else '',
                           courier_order_id=dq['courier_order_id'] if dq else '')

# =================  15. USER PREFERENCES & SIDEBAR STATE =================
@app.route('/api/sidebar/toggle', methods=['POST'])
def sidebar_toggle():
    """Toggle sidebar state"""
    if "logged_in" not in session:
        return jsonify({"status": "error"}), 401
    
    username = session.get("username")
    action = request.form.get("action", "collapse")  # collapse or lock
    
    conn = get_db()
    prefs = conn.execute("SELECT * FROM user_preferences WHERE username=?", (username,)).fetchone()
    
    if not prefs:
        conn.execute("INSERT INTO user_preferences (username, sidebar_collapsed, sidebar_locked) VALUES (?,?,?)",
                     (username, 1 if action == "collapse" else 0, 1 if action == "lock" else 0))
    else:
        if action == "collapse":
            collapsed = 1 - prefs['sidebar_collapsed']
            conn.execute("UPDATE user_preferences SET sidebar_collapsed=? WHERE username=?", (collapsed, username))
        elif action == "lock":
            locked = 1 - prefs['sidebar_locked']
            conn.execute("UPDATE user_preferences SET sidebar_locked=? WHERE username=?", (locked, username))
    
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})

@app.route('/api/user/preferences')
def get_user_preferences():
    """Get user preferences including sidebar state"""
    if "logged_in" not in session:
        return jsonify({"status": "error"}), 401
    
    username = session.get("username")
    conn = get_db()
    prefs = conn.execute("SELECT * FROM user_preferences WHERE username=?", (username,)).fetchone()
    conn.close()
    
    if prefs:
        return jsonify({
            "status": "ok",
            "sidebar_collapsed": prefs['sidebar_collapsed'],
            "sidebar_locked": prefs['sidebar_locked'],
            "theme": prefs['theme']
        })
    
    return jsonify({
        "status": "ok",
        "sidebar_collapsed": 0,
        "sidebar_locked": 0,
        "theme": "light"
    })

# =================  16. DASHBOARD & ALERTS (Anomaly Dashboard) =================
@app.route('/api/anomalies')
@admin_required
def get_anomalies():
    """Get unresolved anomalies"""
    limit = request.args.get("limit", 10, type=int)
    conn = get_db()
    alerts = conn.execute(
        "SELECT * FROM anomaly_alerts WHERE is_resolved=0 ORDER BY date DESC LIMIT ?",
        (limit,)
    ).fetchall()
    conn.close()
    
    return jsonify({
        "status": "ok",
        "alerts": [dict(a) for a in alerts],
        "total": len(alerts)
    })

@app.route('/api/anomalies/resolve/<int:alert_id>', methods=['POST'])
@admin_required
def resolve_anomaly(alert_id):
    """Mark anomaly as resolved"""
    conn = get_db()
    conn.execute("UPDATE anomaly_alerts SET is_resolved=1 WHERE id=?", (alert_id,))
    conn.commit()
    conn.close()
    log_action("ANOMALY_RESOLVED", "Alert Resolved", f"Alert ID: {alert_id}")
    return jsonify({"status": "ok"})
#  NEW: Add Staff & Assign Roles from Settings
@app.route("/settings/add_user", methods=["POST"])
@admin_required
def add_user():
    username = request.form.get("username").strip()
    password = request.form.get("password")
    role = request.form.get("role", "staff") # "manager", "cashier", etc.
    permissions = request.form.getlist("permissions[]") # Checkbox theke asbe
    
    conn = get_db()
    # Check if username already exists
    if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        conn.close()
        return redirect(url_for("settings", msg=" এই ইউজারনেম আগেই আছে!"))

    # Create User
    conn.execute("INSERT INTO users (username, password, role) VALUES (?,?,?)", 
                 (username, hash_password(password), role))
    
    # Insert Checked Permissions
    grantor = session.get("username")
    for perm in permissions:
        conn.execute("INSERT INTO user_permissions (username, permission, granted_by) VALUES (?,?,?)", 
                     (username, perm, grantor))
                     
    conn.commit()
    conn.close()
    log_action("USER_CREATED", "New Staff Added", f"User: {username}, Role: {role}")
    
    return redirect(url_for("settings", msg=" নতুন স্টাফ সফলভাবে যোগ করা হয়েছে!"))
# =================  17. RETURN & EXCHANGE VIEW / UNDO =================

@app.route("/return/view/<int:rid>")
@plan_required("pro")
@permission_required("return_exchange")
def view_return(rid):
    conn = get_db()
    ret = conn.execute("SELECT * FROM returns WHERE id=?", (rid,)).fetchone()
    conn.close()
    if not ret:
        return " Return Record Not Found!", 404
    return jsonify(dict(ret)) # আপাতত JSON হিসেবে ডেটা দেখাবে, পরে HTML বানাতে পারবেন

@app.route("/return/undo/<int:rid>", methods=["POST"])
@plan_required("pro")
@permission_required("return_exchange_undo")
def undo_return(rid):
    conn = get_db()
    ret = conn.execute("SELECT * FROM returns WHERE id=?", (rid,)).fetchone()
    
    if ret:
        conn.execute("UPDATE products SET stock=MAX(0, stock-?) WHERE item_name=?", (ret['qty'], ret['item_name']))
        if ret['refund_amount'] > 0:
            conn.execute("UPDATE wallets SET balance=balance+? WHERE name LIKE '%Cash%'", (ret['refund_amount'],))
        conn.execute("UPDATE sale_items SET qty=qty+? WHERE invoice_no=? AND item_name=?", (ret['qty'], ret['invoice_no'], ret['item_name']))
        conn.execute("DELETE FROM returns WHERE id=?", (rid,))
        
        #  FIX: Undo করার পর Invoice আবার Active করা যাতে নতুন করে বিল বা মডিফাই করা যায়
        rem = conn.execute("SELECT COUNT(*) as c FROM returns WHERE invoice_no=?", (ret['invoice_no'],)).fetchone()['c']
        rem_exc = conn.execute("SELECT COUNT(*) as c FROM exchanges WHERE invoice_no=?", (ret['invoice_no'],)).fetchone()['c']
        if rem == 0 and rem_exc == 0:
            sale = conn.execute("SELECT net_payable, paid_amount FROM sales WHERE invoice_no=?", (ret['invoice_no'],)).fetchone()
            status = 'Paid' if sale['paid_amount'] >= sale['net_payable'] else 'Processing'
            conn.execute("UPDATE sales SET is_returned=0, status=? WHERE invoice_no=?", (status, ret['invoice_no']))
            
    conn.commit(); conn.close()
    log_action("UNDO_RETURN", "Return Undone", f"Reversed Return ID: {rid}")
    return redirect(url_for("return_exchange"))

@app.route("/exchange/undo/<int:eid>", methods=["POST"])
@plan_required("pro")
@permission_required("return_exchange_undo")
def undo_exchange(eid):
    conn = get_db()
    exc = conn.execute("SELECT * FROM exchanges WHERE id=?", (eid,)).fetchone()
    
    if exc:
        conn.execute("UPDATE products SET stock=stock+? WHERE item_code=?", (exc['new_qty'], exc['new_item']))
        conn.execute("UPDATE products SET stock=MAX(0, stock-?) WHERE item_code=?", (exc['return_qty'], exc['return_item']))
        if exc['payment_adjust'] != 0:
            if exc['payment_adjust'] > 0:
                conn.execute("UPDATE wallets SET balance=balance-? WHERE name LIKE '%Cash%'", (exc['payment_adjust'],))
            else:
                conn.execute("UPDATE wallets SET balance=balance+? WHERE name LIKE '%Cash%'", (abs(exc['payment_adjust']),))
        conn.execute("DELETE FROM exchanges WHERE id=?", (eid,))
        
        #  FIX: Undo করার পর Invoice আবার Active করা
        rem = conn.execute("SELECT COUNT(*) as c FROM exchanges WHERE invoice_no=?", (exc['invoice_no'],)).fetchone()['c']
        rem_ret = conn.execute("SELECT COUNT(*) as c FROM returns WHERE invoice_no=?", (exc['invoice_no'],)).fetchone()['c']
        if rem == 0 and rem_ret == 0:
            sale = conn.execute("SELECT net_payable, paid_amount FROM sales WHERE invoice_no=?", (exc['invoice_no'],)).fetchone()
            status = 'Paid' if sale['paid_amount'] >= sale['net_payable'] else 'Processing'
            conn.execute("UPDATE sales SET is_returned=0, status=? WHERE invoice_no=?", (status, exc['invoice_no']))
            
    conn.commit(); conn.close()
    log_action("UNDO_EXCHANGE", "Exchange Undone", f"Reversed Exchange ID: {eid}")
    return redirect(url_for("return_exchange"))
# =================  ROLE MANAGEMENT SYSTEM =================
AVAILABLE_MODULES = {
    " Invoice / বিক্রয়": {
        "invoice_view":   "Invoice দেখা ও প্রিন্ট",
        "invoice_create": "নতুন Invoice তৈরি",
        "invoice_edit":   "Invoice এডিট",
        "invoice_lock":   "Invoice লক / আনলক",
        "due_collection": "Due Collection",
    },
    " Return & Exchange": {
        "return_exchange":      "Return / Exchange করা",
        "return_exchange_undo": "Return / Exchange Undo",
    },
    " Purchase / ক্রয়": {
        "purchase_view":   "Purchase দেখা ও প্রিন্ট",
        "purchase_create": "নতুন Purchase এন্ট্রি",
        "purchase_edit":   "Purchase এডিট",
    },
    " Inventory / স্টক": {
        "inventory_view": "Stock দেখা",
        "inventory_edit": "Price / Combo এডিট",
        "damage_entry":   "Damage Entry করা",
        "damage_undo":    "Damage Undo করা",
    },
    " Parties / সাপ্লায়ার": {
        "parties_manage":       "Party / Supplier সব কাজ",
        "parties_undo":         "Supplier Return Undo",
    },
    " Delivery": {
        "delivery_manage": "Delivery Queue ও Actions",
        "courier_manage":  "Courier ম্যানেজ",
    },
    " Finance / হিসাব": {
        "expenses_manage": "Expenses এন্ট্রি ও Loan",
    },
    " Reports": {
        "reports_view": "Financial Report ও Customer দেখা",
    },
}

@app.route("/settings/roles", methods=["GET", "POST"])
@plan_required("premium")
@admin_required
def role_management():
    conn = get_db()
    msg = ""

    if request.method == "POST":
        action = request.form.get("action")

        # নতুন User/Staff তৈরি করা
        if action == "create_user":
            uname = request.form.get("new_username", "").strip()
            upass = request.form.get("new_password", "").strip()
            urole = request.form.get("new_role", "staff").strip()
            if uname and upass:
                try:
                    conn.execute("INSERT INTO users (username, password, role) VALUES (?,?,?)",
                                 (uname, hash_password(upass), urole))
                    conn.commit()
                    msg = f" '{uname}' user তৈরি হয়েছে!"
                except:
                    msg = " Username already exists!"

        # User Delete করা
        elif action == "delete_user":
            uid = request.form.get("user_id")
            if uid:
                conn.execute("DELETE FROM users WHERE id=? AND role != 'superadmin'", (uid,))
                conn.execute("DELETE FROM user_permissions WHERE username=(SELECT username FROM users WHERE id=?)", (uid,))
                conn.commit()
                msg = "️ User মুছে ফেলা হয়েছে!"

        # Permission Save করা
        elif action == "save_permissions":
            target_user = request.form.get("target_username")
            allowed = request.form.getlist("permissions[]")
            if target_user:
                conn.execute("DELETE FROM user_permissions WHERE username=?", (target_user,))
                for perm in allowed:
                    conn.execute("INSERT INTO user_permissions (username, permission, granted_by) VALUES (?,?,?)",
                                 (target_user, perm, session.get("username")))
                conn.commit()
                msg = f" '{target_user}' এর permissions আপডেট হয়েছে!"

    users = conn.execute("SELECT * FROM users ORDER BY role").fetchall()
    all_perms = conn.execute("SELECT * FROM user_permissions").fetchall()
    conn.close()

    # Permission dict বানানো — {username: [perm1, perm2]}
    perm_map = {}
    for p in all_perms:
        perm_map.setdefault(p['username'], []).append(p['permission'])

    return render_template("role_management.html", users=users, perm_map=perm_map,
                           modules=AVAILABLE_MODULES, msg=msg)
# =================  STEADFAST BULK ORDER =================
@app.route("/api/bulk_steadfast", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def bulk_steadfast():
    body = request.get_json()
    invoices = body.get("invoices", []) if body else []
    if not invoices:
        return jsonify({"status": "error", "message": "কোনো invoice নির্বাচন করা হয়নি!"})

    conn = get_db()
    fresh = conn.execute("SELECT api_key, api_secret FROM couriers WHERE LOWER(name)='steadfast'").fetchone()
    api_key = fresh['api_key'].strip() if fresh and fresh['api_key'] else None
    api_secret = fresh['api_secret'].strip() if fresh and fresh['api_secret'] else None
    if not api_key or not api_secret:
        conn.close()
        return jsonify({"status": "error", "message": "Settings → Courier API থেকে Steadfast Key সেট করুন!"})

    orders = []
    for inv in invoices:
        sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (inv,)).fetchone()
        if not sale:
            continue
        items_list = conn.execute("SELECT item_name, qty FROM sale_items WHERE invoice_no=?", (inv,)).fetchall()
        item_desc = ", ".join([f"{i['item_name']} x{i['qty']}" for i in items_list]) if items_list else "Order"
        address_parts = [sale['address'] or '', sale['thana'] or '' if 'thana' in sale.keys() else '', sale['district'] or '']
        full_address = ", ".join(p for p in address_parts if p and p.strip())
        orders.append({
            "invoice": sale['invoice_no'],
            "recipient_name": sale['customer_name'],
            "recipient_phone": sale['mobile'],
            "recipient_address": full_address,
            "cod_amount": sale['net_payable'],
            "item_description": item_desc,
            "note": "ERP Bulk Order"
        })

    conn.close()
    if not orders:
        return jsonify({"status": "error", "message": "কোনো valid order পাওয়া যায়নি!"})

    headers = {
        "Api-Key": api_key,
        "Secret-Key": api_secret,
        "Content-Type": "application/json"
    }

    try:
        response = requests.post(
            "https://portal.packzy.com/api/v1/create_order/bulk-order",
            json={"data": json.dumps(orders)},
            headers=headers,
            timeout=30
        )
        if response.status_code == 401:
            return jsonify({"status": "error", "message": f" 401 Unauthorized: {response.text[:300]}"})
        if response.status_code not in [200, 201]:
            return jsonify({"status": "error", "message": f" HTTP {response.status_code}: {response.text[:300]}"})

        result = response.json()
        if not isinstance(result, list):
            return jsonify({"status": "error", "message": f"Steadfast অপ্রত্যাশিত response: {str(result)[:300]}"})

        # সফল orders গুলো DB তে Packaging এ পাঠিয়ে দাও
        conn2 = get_db()
        for r in result:
            if r.get("status") == "success" and r.get("tracking_code"):
                conn2.execute(
                    "UPDATE delivery_queue SET courier_order_id=?, tracking_id=?, status='Shipped' WHERE invoice_no=?",
                    (r.get("consignment_id", ""), r.get("tracking_code", ""), r.get("invoice", ""))
                )
        conn2.commit()
        conn2.close()

        success_list = [r for r in result if r.get("status") == "success"]
        failed_list = [r for r in result if r.get("status") != "success"]
        log_action("BULK_STEADFAST", "Bulk Order Sent", f"Total:{len(result)}, OK:{len(success_list)}, Fail:{len(failed_list)}")

        return jsonify({
            "status": "success",
            "total": len(result),
            "success_count": len(success_list),
            "failed_count": len(failed_list),
            "results": result
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})
# =================  STEADFAST AUTO ORDER GENERATOR =================
@app.route("/api/send_steadfast", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def send_steadfast():
    inv = request.form.get("invoice_no")
    conn = get_db()
    sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (inv,)).fetchone()
    if not sale:
        conn.close()
        return jsonify({"status": "error", "message": f"Invoice '{inv}' খুঁজে পাওয়া যায়নি!"})
    courier = conn.execute("SELECT * FROM couriers WHERE LOWER(name)=LOWER(?)", (sale['courier_source'],)).fetchone()
    
    fresh = conn.execute("SELECT api_key, api_secret FROM couriers WHERE LOWER(name)='steadfast'").fetchone()
    api_key = fresh['api_key'].strip() if fresh and fresh['api_key'] else None
    api_secret = fresh['api_secret'].strip() if fresh and fresh['api_secret'] else None
    if not api_key or not api_secret:
        conn.close()
        return jsonify({"status": "error", "message": f"Settings → Courier API Keys থেকে Steadfast এর API Key ও Secret Key সেট করুন! courier_source='{sale['courier_source']}'"})
        
    conn2 = get_db()
    items_list = conn2.execute("SELECT item_name, qty FROM sale_items WHERE invoice_no=?", (inv,)).fetchall()
    conn2.close()
    item_desc = ", ".join([f"{i['item_name']} x{i['qty']}" for i in items_list]) if items_list else "Order"
    payload = {
        "invoice": sale['invoice_no'],
        "recipient_name": sale['customer_name'],
        "recipient_phone": sale['mobile'],
        "recipient_address": ", ".join(p for p in [sale['address'] or '', sale['thana'] or '' if 'thana' in sale.keys() else '', sale['district'] or ''] if p and p.strip()),
        "cod_amount": sale['net_payable'],
        "item_description": item_desc,
        "note": "ERP Auto Order"
    }
    
    headers = {
        "Api-Key": api_key,
        "Secret-Key": api_secret,
        "Content-Type": "application/json"
    }
    
    try:
        response = requests.post("https://portal.packzy.com/api/v1/create_order", json=payload, headers=headers, timeout=15)
        
        if response.status_code == 401:
            conn.close()
            return jsonify({"status": "error", "message": f" Steadfast 401 Unauthorized! কারণ: {response.text[:300]}"})
        
        if response.status_code not in [200, 201]:
            conn.close()
            return jsonify({"status": "error", "message": f" Steadfast HTTP {response.status_code} Error! Response: {response.text[:300]}"})
        
        try:
            res_data = response.json()
        except Exception:
            conn.close()
            return jsonify({"status": "error", "message": f"Steadfast Invalid Response! Status: {response.status_code} | Body: {response.text[:200]}"})
        
        if res_data.get("status") == 200:
            consignment = res_data.get("consignment", {})
            t_code = consignment.get("tracking_code", "")
            c_id = consignment.get("consignment_id", "")
            
            # ট্র্যাকিং আইডি আপডেট করে অর্ডার সরাসরি Shipped-এ পাঠানো
            conn.execute("UPDATE delivery_queue SET courier_order_id=?, tracking_id=?, status='Shipped' WHERE invoice_no=?", (c_id, t_code, inv))
            conn.commit(); conn.close()
            log_action("STEADFAST_AUTO", "Order sent to Shipped via API", f"Invoice: {inv}, Tracking: {t_code}")
            return jsonify({"status": "success", "message": "পার্সেল সফলভাবে Steadfast-এ এন্ট্রি হয়ে Shipped Queue-এ গেছে!"})
            
        else:
            conn.close()
            errors = res_data.get('errors', {})
            main_msg = res_data.get('message', 'Unknown Error')
            return jsonify({"status": "error", "message": f"Steadfast বলছে: {main_msg} | Details: {errors} | Phone: {sale['mobile']} | COD: {sale['net_payable']} | Invoice: {sale['invoice_no']}"})
    except Exception as e:
        conn.close()
        return jsonify({"status": "error", "message": str(e)})
    # =================  STEADFAST BALANCE CHECK =================
@app.route("/api/check_steadfast_balance", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def check_steadfast_balance():
    conn = get_db()
    courier = conn.execute("SELECT * FROM couriers WHERE LOWER(name)='steadfast'").fetchone()
    conn.close()
    if not courier or not courier['api_key'] or not courier['api_secret']:
        return jsonify({"status": "error", "message": "API Key সেট নেই!"})
    try:
        headers = {
            "Api-Key": courier['api_key'].strip(),
            "Secret-Key": courier['api_secret'].strip(),
            "Content-Type": "application/json"
        }
        response = requests.get("https://portal.packzy.com/api/v1/get_balance", headers=headers, timeout=10)
        data = response.json()
        if data.get("status") == 200:
            return jsonify({"status": "success", "message": f" Connection OK! Balance: ৳{data.get('current_balance', 0)}"})
        else:
            return jsonify({"status": "error", "message": f" HTTP {response.status_code} — Keys ভুল বা expired! Steadfast থেকে নতুন Key নিন।"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})
    #  Opening Stock Save Logic
@app.route("/save_manual_product", methods=["POST"])
@permission_required("inventory_edit")
def save_manual_product():
    codes = request.form.getlist("p_code[]")
    names = request.form.getlist("p_name[]")
    categories = request.form.getlist("category[]")
    colors = request.form.getlist("color[]")
    sizes = request.form.getlist("size[]")
    buys = request.form.getlist("p_buy[]")
    sells = request.form.getlist("p_sell[]")
    stocks = request.form.getlist("p_stock[]")
    
    #  ছবি আপলোড লজিক
    image_url = ""
    file = request.files.get("product_image")
    if file and file.filename != '':
        filename = secure_filename(file.filename)
        if filename.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')):
            save_dir = os.path.join(app.config['UPLOAD_FOLDER'], 'products')
            os.makedirs(save_dir, exist_ok=True)
            new_filename = f"opening_{secrets.token_hex(4)}_{filename}"
            filepath = os.path.join(save_dir, new_filename)
            file.save(filepath)
            image_url = f"/static/uploads/products/{new_filename}"

    conn = get_db()
    for i in range(len(names)):
        ic = codes[i].strip()
        if not ic: continue
        
        # ডাটাবেসে চেক করা হচ্ছে অলরেডি আছে কি না
        exists = conn.execute("SELECT * FROM products WHERE item_code=?", (ic,)).fetchone()
        
        if exists:
            new_stock = exists['stock'] + int(stocks[i] or 0)
            # আপডেট করার সময় ছবি থাকলে সেটা দিবে, না থাকলে আগেরটা রাখবে
            final_img = image_url if image_url else exists['image_url']
            conn.execute("UPDATE products SET stock=?, buy_price=?, sell_price=?, image_url=? WHERE item_code=?", 
                         (new_stock, float(buys[i] or 0), float(sells[i] or 0), final_img, ic))
        else:
            conn.execute("""INSERT INTO products 
                (item_code, item_name, category, color, size, buy_price, sell_price, min_sell_price, max_sell_price, stock, image_url) 
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""", 
                (ic, names[i], categories[i], colors[i], sizes[i], 
                 float(buys[i] or 0), float(sells[i] or 0), float(sells[i] or 0), float(sells[i] or 0), 
                 int(stocks[i] or 0), image_url))
            
    conn.commit()
    conn.close()
    return redirect(url_for('settings', msg="Opening stock added successfully!"))

#  Opening Party Dues Save Logic
@app.route("/save_opening_party", methods=["POST"])
@permission_required("parties_manage")
def save_opening_party():
    p_name = request.form.get("party_name").strip()
    mobile = request.form.get("mobile").strip()
    addr = request.form.get("address").strip()
    due_amt = float(request.form.get("opening_due") or 0)
    
    conn = get_db()
    # ১. পার্টি তৈরি করা
    max_id = conn.execute("SELECT COALESCE(MAX(id),0) as m FROM parties").fetchone()["m"]
    p_code = f"SUP-{1001 + max_id}"
    conn.execute("INSERT INTO parties (party_code, party_name, mobile, address) VALUES (?,?,?,?)", (p_code, p_name, mobile, addr))
    
    # ২. যদি বকেয়া থাকে, তবে একটি স্পেশাল পারচেজ ইনভয়েস তৈরি করা
    if due_amt > 0:
        conn.execute("INSERT INTO purchases (pur_no, memo_no, party_name, total_cost, paid_amount, due_amount) VALUES (?,?,?,?,?,?)", 
                     (f"OPEN-{p_code}", "Opening Balance", p_name, due_amt, 0, due_amt))
    
    conn.commit(); conn.close()
    return redirect(url_for('settings', msg=f"Party '{p_name}' added with ৳{due_amt} opening due."))

#  Page Rendering Routes
@app.route("/add_manual_product")
@permission_required("inventory_edit")
def add_manual_product(): return render_template("add_manual_product.html")

@app.route("/add_party_ledger")
@permission_required("parties_manage")
def add_party_ledger():
    conn = get_db()
    # সাম্প্রতিক যুক্ত হওয়া পার্টিদের দেখানোর জন্য (ঐচ্ছিক)
    parties = conn.execute("SELECT p.*, (SELECT due_amount FROM purchases WHERE pur_no = 'OPEN-'||p.party_code) as opening_due FROM parties p ORDER BY id DESC LIMIT 10").fetchall()
    conn.close()
    return render_template("add_party_ledger.html", parties=parties)
# 1. Billing & Sales Page
@app.route('/billing_sales')
def billing_sales():
    return render_template('billing_sales.html', shop_name="Your Shop")

# 2. Purchase Section Page
@app.route('/purchase_section')
def purchase_section():
    return render_template('purchase_section.html', shop_name="Your Shop")

# 3. Delivery Section Page
@app.route('/delivery_section')
@admin_required
@plan_required("pro")
def delivery_section():
    return render_template('delivery_section.html', shop_name="Your Shop")

# 4. Wallet Management Page
@app.route('/wallet_management')
def wallet_management():
    return render_template('wallet_management.html', shop_name="Your Shop")

# 5. Supplier & Bank Page
@app.route('/supplier_bank')
@admin_required
@plan_required("pro")
def supplier_bank():
    return render_template('supplier_bank.html', shop_name="Your Shop")

# 6. Activity & Reports Page
@app.route('/activity_reports')
@admin_required
@plan_required("premium")
def activity_reports():
    return render_template('activity_reports.html', shop_name="Your Shop")
# app.py এর শেষে
@app.route("/bulk_print_packaging")
@permission_required("delivery_manage")
def bulk_print_packaging():
    inv_nos = request.args.get("invoices", "").split(",")
    conn = get_db()
    all_data = []
    for inv in inv_nos:
        if not inv: continue
        dq = conn.execute("SELECT courier_order_id, tracking_id FROM delivery_queue WHERE invoice_no=?", (inv,)).fetchone()
        items = conn.execute("""
            SELECT si.*, p.image_url, p.color, p.size 
            FROM sale_items si 
            LEFT JOIN products p ON si.item_code = p.item_code 
            WHERE si.invoice_no=?
        """, (inv,)).fetchall()
        all_data.append({
            "invoice_no": inv,
            "tracking_id": dq['tracking_id'] if dq else '',
            "courier_order_id": dq['courier_order_id'] if dq else '',
            "order_items": items  # <-- শুধু এই নামটা চেঞ্জ করা হয়েছে
        })
    conn.close()
    return render_template("bulk_packaging_print.html", all_data=all_data)

# =================  PACKAGING QUEUE SYSTEM =================
# =================  PACKAGING QUEUE SYSTEM =================
@app.route("/packaging_queue")
@plan_required("pro")
@permission_required("delivery_manage")
def packaging_queue():
    conn = get_db()
    search_q = request.args.get("q", "").strip().lower()

    # শুধু Confirmed (Ready to Ship) orders — New Orders section
    pending = conn.execute("""
        SELECT dq.*, s.mobile, s.customer_name, s.address, s.thana, s.district,
               s.net_payable, s.paid_amount, s.date as order_date
        FROM delivery_queue dq 
        JOIN sales s ON dq.invoice_no=s.invoice_no 
        WHERE dq.status='Shipped' 
          AND COALESCE(dq.label_printed, 0) = 0 
          AND COALESCE(dq.checklist_printed, 0) = 0
        ORDER BY dq.id ASC
    """).fetchall()

    pending_list = []
    for d in pending:
        d_dict = dict(d)
        items = conn.execute("""
            SELECT si.item_name, si.qty, COALESCE(p.image_url,'') as image_url,
                   COALESCE(p.color,'') as color, COALESCE(p.size,'') as size
            FROM sale_items si LEFT JOIN products p ON si.item_code=p.item_code
            WHERE si.invoice_no=?
        """, (d['invoice_no'],)).fetchall()
        d_dict['order_items'] = [dict(i) for i in items]
        d_dict['total_qty'] = sum(i['qty'] for i in items)
        if search_q:
            haystack = f"{d_dict.get('invoice_no','')} {d_dict.get('customer_name','')} {d_dict.get('mobile','')}".lower()
            if search_q not in haystack:
                continue
        pending_list.append(d_dict)

    pending_list.sort(key=lambda x: -(x.get('total_qty') or 0))

    today_str = date.today().isoformat()
    printed_batches = conn.execute(
        "SELECT * FROM packaging_batches WHERE batch_date=? ORDER BY id DESC", 
        (today_str,)
    ).fetchall()
    printed_batches = [dict(b) for b in printed_batches]

    conn.close()

    return render_template("packaging_queue.html", 
                           pending=pending_list,
                           pending_printed=[],
                           search_q=search_q, 
                           printed_batches=printed_batches)
#  NEW: আলাদা Printed History পেজ
@app.route("/printed_history")
@plan_required("pro")
@permission_required("delivery_manage")
def printed_history():
    conn = get_db()
    filter_type = request.args.get("filter_type", "today")
    custom_date = request.args.get("custom_date", "")
    search_q = request.args.get("q", "").strip()

    # যেগুলোর প্রিন্ট কাউন্ট ০ এর বেশি, সেগুলো আনবে
    query = """
        SELECT dq.*, s.customer_name, s.mobile, s.net_payable,
               pb.created_by as printed_by, pb.created_at as print_time
        FROM delivery_queue dq
        JOIN sales s ON dq.invoice_no = s.invoice_no
        LEFT JOIN packaging_batches pb ON dq.packaging_batch_id = pb.id
        WHERE (COALESCE(dq.label_printed, 0) > 0 OR COALESCE(dq.checklist_printed, 0) > 0)
    """
    params = []

    # Date Filters (অটোমেটিক Today ডিফল্ট থাকবে)
    if custom_date:
        query += " AND (date(pb.created_at) = ? OR date(dq.date) = ?)"
        params.extend([custom_date, custom_date])
    elif filter_type == "today":
        query += " AND (date(pb.created_at) = date('now') OR date(dq.date) = date('now'))"
    elif filter_type == "yesterday":
        query += " AND (date(pb.created_at) = date('now', '-1 day') OR date(dq.date) = date('now', '-1 day'))"

    if search_q:
        query += " AND (dq.invoice_no LIKE ? OR s.customer_name LIKE ? OR s.mobile LIKE ?)"
        params.extend([f"%{search_q}%", f"%{search_q}%", f"%{search_q}%"])

    query += " ORDER BY dq.id DESC"
    
    history = conn.execute(query, params).fetchall()
    conn.close()
    
    return render_template("printed_history.html", history=history, filter_type=filter_type, custom_date=custom_date, search_q=search_q)



@app.route("/packaging_preview")
@plan_required("pro")
@permission_required("delivery_manage")
def packaging_preview():
    inv_nos = request.args.get("invoices", "").split(",")
    conn = get_db()
    orders = []
    for inv in inv_nos:
        inv = inv.strip()
        if not inv: continue
        sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (inv,)).fetchone()
        dq = conn.execute("SELECT * FROM delivery_queue WHERE invoice_no=?", (inv,)).fetchone()
        items = conn.execute("""
            SELECT si.*, COALESCE(p.image_url,'') as image_url,
                   COALESCE(p.color,'') as color, COALESCE(p.size,'') as size
            FROM sale_items si LEFT JOIN products p ON si.item_code=p.item_code
            WHERE si.invoice_no=?
        """, (inv,)).fetchall()
        if sale:
            orders.append({
                'invoice_no': inv,
                'sale': dict(sale),
                'dq': dict(dq) if dq else {},
                'order_items': [dict(i) for i in items]
            })
    conn.close()
    return render_template("packaging_preview.html", orders=orders)


@app.route("/packaging_label_print")
@plan_required("pro")
@permission_required("delivery_manage")
def packaging_label_print():
    inv_nos = request.args.get("invoices", "").split(",")
    conn = get_db()
    orders = []
    for inv in inv_nos:
        inv = inv.strip()
        if not inv: continue
        sale = conn.execute("SELECT * FROM sales WHERE invoice_no=?", (inv,)).fetchone()
        dq = conn.execute("SELECT * FROM delivery_queue WHERE invoice_no=?", (inv,)).fetchone()
        items = conn.execute("""
            SELECT si.*, COALESCE(p.image_url,'') as image_url,
                   COALESCE(p.color,'') as color, COALESCE(p.size,'') as size
            FROM sale_items si LEFT JOIN products p ON si.item_code=p.item_code
            WHERE si.invoice_no=?
        """, (inv,)).fetchall()
        if sale:
            orders.append({
                'invoice_no': inv,
                'sale': dict(sale),
                'dq': dict(dq) if dq else {},
                'order_items': [dict(i) for i in items]
            })
    conn.close()
    return render_template("packaging_label_print.html", orders=orders)


@app.route("/packaging_checklist/<int:batch_id>")
@plan_required("pro")
@permission_required("delivery_manage")
def packaging_checklist(batch_id):
    conn = get_db()
    batch = conn.execute("SELECT * FROM packaging_batches WHERE id=?", (batch_id,)).fetchone()
    if not batch:
        conn.close()
        return "Batch not found", 404
    inv_list = batch['invoice_nos'].split(',') if batch['invoice_nos'] else []
    orders = []
    for idx, inv in enumerate(inv_list, 1):
        inv = inv.strip()
        row = conn.execute("""
            SELECT s.invoice_no, s.customer_name, s.mobile, s.net_payable, s.address,
                   s.thana, s.district, dq.courier_name, dq.tracking_id
            FROM sales s LEFT JOIN delivery_queue dq ON s.invoice_no=dq.invoice_no
            WHERE s.invoice_no=?
        """, (inv,)).fetchone()
        if row:
            r = dict(row)
            items = conn.execute("""
                SELECT item_name, qty FROM sale_items WHERE invoice_no=?
            """, (inv,)).fetchall()
            r['order_items'] = [dict(i) for i in items]
            r['serial'] = idx
            orders.append(r)
    conn.close()
    return render_template("packaging_checklist.html", batch=dict(batch), orders=orders)


@app.route("/api/packaging/mark_printed", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def packaging_mark_printed():
    data = request.get_json()
    inv_nos = data.get("invoices", [])
    print_type = data.get("type", "label") # label নাকি checklist সেটা বুঝবে

    if not inv_nos:
        return jsonify({"status": "error", "message": "No invoices"}), 400
    
    conn = get_db()
    today_str = date.today().isoformat()
    username = session.get("username", "admin")
    
    if print_type == "checklist":
        # Checklist এর জন্য Batch তৈরি হবে — print_mode (label/preview) ও save হবে
        pmode = data.get("print_mode", "label")
        conn.execute("INSERT INTO packaging_batches (batch_date, created_by, total_orders, invoice_nos, print_type) VALUES (?, ?, ?, ?, ?)", 
                     (today_str, username, len(inv_nos), ','.join(inv_nos), pmode))
        batch_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        
        for inv in inv_nos:
            conn.execute("UPDATE delivery_queue SET checklist_printed = COALESCE(checklist_printed, 0) + 1, packaging_batch_id=? WHERE invoice_no=?", (batch_id, inv))
    else:
        # Label/Preview এর জন্য শুধু কাউন্ট বাড়বে
        for inv in inv_nos:
            conn.execute("UPDATE delivery_queue SET label_printed = COALESCE(label_printed, 0) + 1 WHERE invoice_no=?", (inv,))
            
    conn.commit()
    conn.close()
    if print_type == "checklist":
        return jsonify({"status": "ok", "batch_id": batch_id})
    return jsonify({"status": "ok"})


#  NEW: Order ID স্ক্যান করে Shipped করার নতুন সিস্টেম
@app.route("/api/packaging/verify_shipped", methods=["POST"])
@plan_required("pro")
@permission_required("delivery_manage")
def packaging_verify_shipped():
    data = request.get_json()
    inv = data.get("invoice_no", "").strip()

    if not inv: return jsonify({"status": "error", "message": "Invoice No empty!"})

    conn = get_db()
    order = conn.execute("SELECT status FROM delivery_queue WHERE invoice_no=?", (inv,)).fetchone()

    if not order:
        conn.close(); return jsonify({"status": "error", "message": f" {inv} খুঁজে পাওয়া যায়নি!"})
    if order['status'] == 'Shipped':
        conn.close(); return jsonify({"status": "error", "message": f"️ {inv} আগেই Shipped হয়ে গেছে!"})

    # Shipped মার্ক করুন (Packaging Queue থেকে গায়েব হয়ে ডেলিভারি সেকশনে যাবে)
    conn.execute("UPDATE delivery_queue SET status='Shipped' WHERE invoice_no=?", (inv,))
    conn.commit()
    conn.close()

    log_action("ORDER_VERIFIED", "Packaging Verified & Shipped", f"Invoice: {inv}")
    return jsonify({"status": "success", "message": f" {inv} সফলভাবে Shipped হয়েছে!"})
#  NEW: Checklist প্রিন্ট করার পর কাউন্ট বাড়ানোর API
@app.route("/api/packaging/mark_checklist_printed/<int:batch_id>", methods=["POST"])
@permission_required("delivery_manage")
def mark_checklist_printed(batch_id):
    conn = get_db()
    # ব্যাচের প্রিন্ট কাউন্ট ১ বাড়ানো হচ্ছে
    conn.execute("UPDATE packaging_batches SET checklist_printed = COALESCE(checklist_printed, 0) + 1 WHERE id=?", (batch_id,))
    conn.commit()
    conn.close()
    return jsonify({"status": "success"})
# =================  REAL-TIME PRESENCE (SOCKETIO) =================

@socketio.on('join_presence_room')
def handle_join_page(data):
    """User kon page-e ache tar ekta room-e join korbe"""
    page_name = data.get('page', 'general')
    join_room(page_name)

@socketio.on('input_focus_change')
def handle_focus_change(data):
    """Kono user input box-e click korle ba chere dile baki shobai-ke janiye dibe"""
    page_name = data.get('page', 'general')
    # Baki shobai-ke signal pathano holo (nijeke chara)
    emit('update_user_presence', data, room=page_name, include_self=False)
# =================  NGROK ONLINE ACCESS =================
import threading
_ngrok_tunnel = None

@app.route("/settings/save_ngrok", methods=["POST"])
@admin_required
@plan_required("premium")
def save_ngrok():
    token = request.form.get("ngrok_token", "").strip()
    domain = request.form.get("ngrok_domain", "").strip()
    conn = get_db()
    conn.execute("UPDATE settings SET ngrok_token=?, ngrok_domain=? WHERE id=1", (token, domain))
    conn.commit(); conn.close()
    return redirect(url_for("settings", success="1"))

@app.route("/api/ngrok/start", methods=["POST"])
@admin_required
@plan_required("premium")
def ngrok_start():
    global _ngrok_tunnel
    try:
        from pyngrok import ngrok, conf
        conn = get_db()
        st = conn.execute("SELECT ngrok_token, ngrok_domain FROM settings WHERE id=1").fetchone()
        conn.close()
        token = st['ngrok_token'] if st else ''
        domain = st['ngrok_domain'] if st else ''
        if not token:
            return jsonify({"status": "error", "message": "Ngrok Token দেওয়া নেই!"})
        
        conf.get_default().auth_token = token
        # Ngrok সার্ভার ইন্ডিয়া (in) বা এশিয়া-প্যাসিফিক (ap) তে সেট করা হলো সুপার ফাস্ট স্পিডের জন্য
        conf.get_default().region = "in" 
        
        if _ngrok_tunnel:
            try: ngrok.disconnect(_ngrok_tunnel.public_url)
            except: pass
        if domain:
            _ngrok_tunnel = ngrok.connect(5001, domain=domain)
        else:
            _ngrok_tunnel = ngrok.connect(5001)
        return jsonify({"status": "ok", "url": _ngrok_tunnel.public_url})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})

@app.route("/api/ngrok/stop", methods=["POST"])
@admin_required
@plan_required("premium")
def ngrok_stop():
    global _ngrok_tunnel
    try:
        from pyngrok import ngrok
        if _ngrok_tunnel:
            ngrok.disconnect(_ngrok_tunnel.public_url)
            _ngrok_tunnel = None
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})

@app.route("/api/ngrok/status", methods=["GET"])
@admin_required
@plan_required("premium")
def ngrok_status():
    global _ngrok_tunnel
    if _ngrok_tunnel:
        return jsonify({"status": "running", "url": _ngrok_tunnel.public_url})
    return jsonify({"status": "stopped"})
# ═══════════════════════════════════════
#  LIVE PRESENCE SYSTEM (UPDATED)
# ═══════════════════════════════════════
active_connections = {}

@socketio.on('user_enter_page')
def handle_user_enter(data):
    sid = request.sid
    username = session.get('username') or data.get('username', 'Unknown')
    role = session.get('role') or data.get('role', 'staff')
    page = data.get('page', '/')
    
    active_connections[sid] = {'sid': sid, 'username': username, 'page': page, 'role': role}
    
    unique_users = {conn['username']: conn for conn in active_connections.values()}
    emit('all_active_users', list(unique_users.values()), broadcast=True)

@socketio.on('user_leave_page')
def handle_user_leave(data):
    sid = request.sid
    if sid in active_connections:
        del active_connections[sid]
    unique_users = {conn['username']: conn for conn in active_connections.values()}
    emit('all_active_users', list(unique_users.values()), broadcast=True)

@socketio.on('disconnect')
def handle_disconnect():
    sid = request.sid
    if sid in active_connections:
        del active_connections[sid]
    unique_users = {conn['username']: conn for conn in active_connections.values()}
    emit('all_active_users', list(unique_users.values()), broadcast=True)

# ═══════════════════════════════════════
# ═══════════════════════════════════════════════════
# ️ GITHUB CLOUD BACKUP & RESTORE SYSTEM
#    GitHub Token এখন app.py তে নেই!
#    সব কিছু Cloudflare Worker proxy করে।
#    Worker এ শুধু GITHUB_TOKEN secret set করুন।
# ═══════════════════════════════════════════════════

def _worker_backup(method, lic_key, filename=None, data=None, raw_download=False):
    """Cloudflare Worker এর backup proxy call করো — GitHub token app.py তে লাগবে না"""
    if raw_download:
        # Restore: actual zip bytes নামিয়ে আনো
        url = f"{WORKER_URL}/backup/{lic_key}/{filename}/raw"
    elif filename:
        url = f"{WORKER_URL}/backup/{lic_key}/{filename}"
    else:
        url = f"{WORKER_URL}/backup/{lic_key}"

    headers = {"Content-Type": "application/json"}
    resp = requests.request(
        method, url, headers=headers,
        json=data if data else None,
        timeout=60
    )
    if raw_download:
        return resp  # raw bytes response
    return resp.json() if resp.content else {}

def backup_db_to_cloud(manual=False):
    """DB zip করে Cloudflare Worker এর মাধ্যমে GitHub-এ upload
    - Auto: দিনে ১ বার
    - Manual: দিনে সর্বোচ্চ ২ বার — Cloudflare KV তে track হয়
    """
    import base64
    try:
        if not check_internet():
            return False, "ইন্টারনেট নেই"

        conn = get_db()
        st = conn.execute(
            "SELECT license_key, last_cloud_backup, plan FROM settings WHERE id=1"
        ).fetchone()
        conn.close()

        if not st or not st['license_key']:
            return False, "License key নেই"

        if st['plan'] not in ('pro', 'premium'):
            return False, "Cloud Backup শুধু Pro/Premium plan-এ পাওয়া যায়"

        today_str = date.today().isoformat()
        lic_key   = st['license_key'].strip()

        if manual:
            #  Worker KV তে count check করো — না থাকলে local DB fallback
            try:
                chk = requests.get(f"{WORKER_URL}/backup-count/{lic_key}", timeout=8)
                if chk.status_code == 200:
                    #  Worker এ endpoint আছে → Worker দিয়ে count করো
                    chk_data = chk.json()
                    remaining = int(chk_data.get("remaining", 2))
                    if remaining <= 0:
                        return False, " আজকের ২টি Manual Backup সীমা শেষ! আগামীকাল আবার চেষ্টা করুন।"
                else:
                    #  Worker এ endpoint নেই → local DB দিয়ে count করো (fallback)
                    conn_chk = get_db()
                    st_chk = conn_chk.execute("SELECT manual_backup_date, manual_backup_count FROM settings WHERE id=1").fetchone()
                    conn_chk.close()
                    today_chk = date.today().isoformat()
                    used_local = (st_chk['manual_backup_count'] or 0) if (st_chk and st_chk['manual_backup_date'] == today_chk) else 0
                    if used_local >= 2:
                        return False, " আজকের ২টি Manual Backup সীমা শেষ! আগামীকাল আবার চেষ্টা করুন।"
            except Exception as ex:
                logging.warning(f"backup-count check failed: {ex}")
        else:
            if st['last_cloud_backup'] == today_str:
                return True, "আজকে already auto backup হয়েছে"

        db_file  = os.path.join(DATA_DIR, "erp_database_new.db")
        zip_file = os.path.join(DATA_DIR, "backup_temp.zip")

        if not os.path.exists(db_file):
            return False, "Database file নেই"

        with zipfile.ZipFile(zip_file, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.write(db_file, arcname="erp_database_new.db")

        with open(zip_file, 'rb') as f:
            zip_b64 = base64.b64encode(f.read()).decode()

        if os.path.exists(zip_file):
            os.remove(zip_file)

        for filename in ["latest.db.zip", f"{today_str}.db.zip"]:
            existing = _worker_backup("GET", lic_key, filename)
            sha = existing.get("sha", "")
            payload = {
                "message": f"{'Manual' if manual else 'Auto'} backup {today_str}",
                "content": zip_b64,
                "branch":  "main"
            }
            if sha:
                payload["sha"] = sha
            result = _worker_backup("PUT", lic_key, filename, data=payload)
            if "content" not in result and "commit" not in result:
                return False, f"Backup upload failed: {result.get('message', 'Unknown error')}"

        conn2 = get_db()
        conn2.execute("UPDATE settings SET last_cloud_backup=? WHERE id=1", (today_str,))
        conn2.commit(); conn2.close()

        if manual:
            try:
                inc = requests.post(f"{WORKER_URL}/backup-count/{lic_key}", timeout=8)
                if inc.status_code == 200:
                    # Worker এ count increment হলো
                    inc_data = inc.json()
                    remaining = inc_data.get("remaining", 0)
                    return True, f"️ Cloud Backup সফল! আজকে আর {remaining}টি manual backup করতে পারবেন।"
                else:
                    # Worker endpoint নেই → local DB তে count রাখো (fallback)
                    conn_inc = get_db()
                    st_inc = conn_inc.execute("SELECT manual_backup_date, manual_backup_count FROM settings WHERE id=1").fetchone()
                    today_inc = date.today().isoformat()
                    used_now = (st_inc['manual_backup_count'] or 0) if (st_inc and st_inc['manual_backup_date'] == today_inc) else 0
                    conn_inc.execute("UPDATE settings SET manual_backup_date=?, manual_backup_count=? WHERE id=1", (today_inc, used_now + 1))
                    conn_inc.commit(); conn_inc.close()
                    remaining_local = max(0, 2 - (used_now + 1))
                    return True, f"️ Cloud Backup সফল! আজকে আর {remaining_local}টি manual backup করতে পারবেন।"
            except Exception:
                pass
            return True, "️ Cloud Backup সফল!"
        else:
            return True, "️ Auto Cloud Backup সফল!"

    except Exception as e:
        if os.path.exists(os.path.join(DATA_DIR, "backup_temp.zip")):
            os.remove(os.path.join(DATA_DIR, "backup_temp.zip"))
        return False, str(e)

def restore_db_from_cloud(lic_key):
    """Cloudflare Worker এর মাধ্যমে GitHub থেকে latest backup নামিয়ে restore"""
    try:
        if not check_internet():
            return False, "ইন্টারনেট ছাড়া restore সম্ভব নয়"

        # Worker /raw route → actual zip bytes পাঠাবে (token app.py জানে না)
        resp = _worker_backup("GET", lic_key.strip(), "latest.db.zip", raw_download=True)

        if resp.status_code == 404:
            return False, "এই license-এর কোনো backup পাওয়া যায়নি!"
        if resp.status_code != 200:
            return False, f"Backup download ব্যর্থ (HTTP {resp.status_code})"

        temp_zip = os.path.join(DATA_DIR, "cloud_restore_temp.zip")
        with open(temp_zip, 'wb') as f:
            f.write(resp.content)

        # বর্তমান DB-র safety backup
        db_file = os.path.join(DATA_DIR, "erp_database_new.db")
        if os.path.exists(db_file):
            shutil.copy(db_file, os.path.join(DATA_DIR, "erp_database_new_before_restore.db"))

        #  Path Traversal Protection
        with zipfile.ZipFile(temp_zip, 'r') as zf:
            base_dir = os.path.abspath(".")
            safe_members = []
            for member in zf.namelist():
                resolved = os.path.abspath(os.path.join(base_dir, member))
                if resolved.startswith(base_dir + os.sep):
                    safe_members.append(member)
            zf.extractall(".", members=safe_members)

        if os.path.exists(temp_zip):
            os.remove(temp_zip)

        return True, " সফলভাবে GitHub থেকে সব ডেটা Restore হয়েছে!"

    except Exception as e:
        return False, f"Restore ব্যর্থ: {str(e)}"


# ═══════════════════════════════════════════════════
#  INTERNET MONITOR + EVENT-DRIVEN TASK RUNNER
# ═══════════════════════════════════════════════════
import threading, time as _time

_internet_event = threading.Event()  # Internet ফিরে এলে এই event fire হবে
_prev_internet   = False             # আগের internet অবস্থা

def _internet_monitor():
    """প্রতি ৩০ সেকেন্ডে internet check। না থেকে ফিরে আসলে event fire করে।"""
    global _prev_internet
    _time.sleep(3)  # App load পর্যন্ত অপেক্ষা
    # প্রথমবার internet থাকলেও event দাও — startup tasks চালানোর জন্য
    if check_internet():
        _internet_event.set()
        _prev_internet = True
    while True:
        _time.sleep(5)   # ৫ সেকেন্ড পর পর check — internet আসার সাথে সাথে fast response
        now = check_internet()
        if now and not _prev_internet:
            # Internet ফিরে এসেছে — event fire!
            _internet_event.set()
        _prev_internet = now

_last_update_check_date = ''  # in-memory daily guard for update check

def _task_runner():
    """
    ডিজাইন:
      - প্রতিদিন প্রতিটা task মাত্র ১ বার করে।
      - Internet না থাকলে চুপচাপ অপেক্ষা করে।
      - Internet আসলে pending task গুলো একবার চেষ্টা করে, তারপর ঘুম।
      - Task fail হলে কোনো tight loop নেই — পরের বার internet আসলে আবার চেষ্টা।
      - সব task আজকের জন্য done হলে internet আসুক বা যাক — কিছুই হবে না।
    """
    global _ngrok_tunnel, _last_update_check_date
    while True:
        _internet_event.wait()   # Internet না আসা পর্যন্ত ঘুমাও
        _internet_event.clear()  # Event reset — পরের event এর জন্য ready

        today = date.today().isoformat()

        # ══ TASK 1: License verify — আজকে এখনো হয়নি? ══
        try:
            _c = get_db()
            _st = _c.execute("SELECT * FROM settings WHERE id=1").fetchone()
            _c.close()
            if _st and _st['license_key'] and _st['last_checked'] != today:
                inst = _st['installation_id'] or 'local'
                ok, _, plan = verify_with_master(_st['license_key'], inst)
                if ok:
                    _c2 = get_db()
                    _h = generate_license_hash(today, 'Active', 'None')
                    _c2.execute(
                        "UPDATE settings SET last_checked=?, license_status='Active', "
                        "grace_start_date=NULL, license_hash=?, plan=? WHERE id=1",
                        (today, _h, plan or 'free'))
                    _c2.commit(); _c2.close()
                # fail হলে? পরের internet event এ last_checked != today থাকবে → আবার চেষ্টা হবে
        except:
            pass

        # ══ TASK 2: Ngrok auto connect — প্রতিবার internet আসলে fresh connect ══
        try:
            from pyngrok import ngrok as _ngrok, conf as _conf
            _db = get_db()
            _ns = _db.execute("SELECT ngrok_token, ngrok_domain FROM settings WHERE id=1").fetchone()
            _db.close()
            _tok = (_ns['ngrok_token'] or '').strip() if _ns else ''
            _dom = (_ns['ngrok_domain'] or '').strip() if _ns else ''
            if _tok:
                # আগের tunnel থাকলে আগে kill — তারপর fresh connect
                try:
                    _ngrok.kill()
                except:
                    pass
                _conf.get_default().auth_token = _tok
                _ngrok_tunnel = _ngrok.connect(5001, domain=_dom) if _dom else _ngrok.connect(5001)
        except:
            _ngrok_tunnel = None  # পরের internet event এ retry হবে

        # ══ TASK 3: Daily Cloud Backup — আজকে এখনো হয়নি? ══
        try:
            _c3 = get_db()
            _bk = _c3.execute("SELECT last_cloud_backup, license_key FROM settings WHERE id=1").fetchone()
            _c3.close()
            if _bk and _bk['license_key'] and _bk['last_cloud_backup'] != today:
                backup_db_to_cloud()
                # backup_db_to_cloud নিজেই last_cloud_backup update করে
                # fail হলে last_cloud_backup != today থাকবে → পরের event এ retry
        except:
            pass

        # ══ TASK 4: Daily Update Check — আজকে এখনো হয়নি? ══
        if _last_update_check_date != today:
            _last_update_check_date = today  # আগেই mark — fail হলেও আজ আর retry নয়
            try:
                _cu = get_db()
                _us = _cu.execute("SELECT license_key, app_version FROM settings WHERE id=1").fetchone()
                _cu.close()
                _upd_doc = _fb_get_update_doc()
                if _upd_doc and _us:
                    _cur_v = (_us['app_version'] or '1.0.0')
                    _rem_v = _upd_doc.get('version', '1.0.0')
                    _tgt   = _upd_doc.get('target', 'all')
                    _pu    = _upd_doc.get('patch_url', '')
                    _lk    = (_us['license_key'] or '')
                    if (_tgt == 'all' or _tgt == _lk) and \
                       _ver_tuple(_rem_v) > _ver_tuple(_cur_v) and _pu:
                        if _apply_patch_from_url(_pu, _rem_v):
                            _auto_restart()
            except:
                pass

        # কোনো loop নেই! পরের internet event পর্যন্ত ঘুমাও।
        # আজকের কাজ শেষ হলে সব guard block করবে।
        # কোনো task fail হলে পরের internet event এ naturally retry হবে।

threading.Thread(target=_internet_monitor, daemon=True).start()
threading.Thread(target=_task_runner,      daemon=True).start()




_update_info_cache = {"data": None, "ts": 0}  #  FIX: 1 ঘণ্টা cache

@app.route("/system/update_info")
@admin_required
def update_info():
    """Settings page এ update notification দেখানোর জন্য — শুধু check, install করে না"""
    global _update_info_cache
    #  FIX: প্রতি settings load এ Worker call না করে 1 ঘণ্টা cache করো
    import time as _t
    now_ts = _t.time()
    if _update_info_cache["data"] and now_ts - _update_info_cache["ts"] < 3600:
        return jsonify(_update_info_cache["data"])
    try:
        conn = get_db()
        st = conn.execute("SELECT license_key, app_version FROM settings WHERE id=1").fetchone()
        conn.close()
        current_ver = (st['app_version'] or '1.0.0') if st else '1.0.0'
        license_key = (st['license_key'] or '') if st else ''
        doc = _fb_get_update_doc()
        _update_info_cache["ts"] = now_ts  # Fetched — cache time update
        if not doc:
            result = {"status": "up_to_date", "current": current_ver}
            _update_info_cache["data"] = result
            return jsonify(result)
        remote_ver = doc.get('version', '1.0.0')
        target     = doc.get('target', 'all')
        message    = doc.get('message', 'নতুন আপডেট পাওয়া গেছে!')
        if target != 'all' and target != license_key:
            result = {"status": "not_targeted", "current": current_ver}
            _update_info_cache["data"] = result
            return jsonify(result)
        if _ver_tuple(remote_ver) <= _ver_tuple(current_ver):
            result = {"status": "up_to_date", "current": current_ver, "remote": remote_ver}
            _update_info_cache["data"] = result
            return jsonify(result)
        result = {"status": "update_available", "current": current_ver, "remote": remote_ver, "message": message}
        _update_info_cache["data"] = result
        return jsonify(result)
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)})

_backup_status_cache = {"data": None, "ts": 0}  #  FIX: 5 মিনিট cache

@app.route("/settings/backup_status")
@admin_required
def backup_status():
    """Cloudflare KV থেকে আজকের backup count দেখাও"""
    global _backup_status_cache
    #  FIX: প্রতি page load এ Worker call না করে 5 মিনিট cache করো
    import time as _t
    now_ts = _t.time()
    if _backup_status_cache["data"] and now_ts - _backup_status_cache["ts"] < 300:
        return jsonify(_backup_status_cache["data"])
    try:
        conn = get_db()
        st = conn.execute("SELECT license_key FROM settings WHERE id=1").fetchone()
        conn.close()
        lic_key = (st['license_key'] or '').strip() if st else ''
        if not lic_key:
            result = {"used": 0, "remaining": 2, "limit": 2}
            _backup_status_cache = {"data": result, "ts": now_ts}
            return jsonify(result)
        chk = requests.get(f"{WORKER_URL}/backup-count/{lic_key}", timeout=5)
        if chk.status_code != 200:
            result = {"used": 0, "remaining": 2, "limit": 2}
            _backup_status_cache = {"data": result, "ts": now_ts}
            return jsonify(result)
        data      = chk.json()
        used      = int(data.get("count", 0) or 0)
        remaining = int(data.get("remaining", 2) or 2)
        result = {"used": used, "remaining": remaining, "limit": 2}
        _backup_status_cache = {"data": result, "ts": now_ts}
        return jsonify(result)
    except Exception:
        result = {"used": 0, "remaining": 2, "limit": 2}
        return jsonify(result)

@app.route("/settings/manual_cloud_backup", methods=["POST"])
@admin_required
def manual_cloud_backup():
    #  Counting is handled entirely by Cloudflare Worker KV — no local DB tracking
    success, msg = backup_db_to_cloud(manual=True)
    if success:
        log_action("CLOUD_BACKUP", "Manual Cloud Sync", "DB uploaded to GitHub")
    return redirect(url_for('settings', msg=msg))

@app.route("/cloud_restore", methods=["POST"])
def cloud_restore_route():
    lic_key = request.form.get("license_key", "").strip()
    if not lic_key:
        return render_template("setup.html", error="License Key দিন!")
    success, msg = restore_db_from_cloud(lic_key)
    if success:
        return redirect(url_for('login'))
    return render_template("setup.html", error=msg)

# ═══════════════════════════════════════════════════════
#  LAUNCHER BRIDGE — Localhost Only (No Auth Required)
# ═══════════════════════════════════════════════════════
@app.route("/internal/status", methods=["GET"])
def internal_status():
    """Launcher এর জন্য — শুধু localhost থেকে call করা যাবে।"""
    client_ip = request.remote_addr
    if client_ip not in ("127.0.0.1", "::1"):
        abort(403)
    global _ngrok_tunnel
    ngrok_url = ""
    if _ngrok_tunnel:
        try:
            ngrok_url = _ngrok_tunnel.public_url
        except Exception:
            ngrok_url = ""
    return jsonify({
        "app": "running",
        "ngrok_url": ngrok_url,
        "ngrok_active": bool(ngrok_url)
    })

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    
    print(f"[OK] ERP Server is running on http://0.0.0.0:{port}")
    socketio.run(app, host='0.0.0.0', port=port, allow_unsafe_werkzeug=True)

# ═══════════════════════════════════════════════════════
# ── Auto Update System (License Panel Push Update) ──
# ═══════════════════════════════════════════════════════
# Cloudflare Worker থেকে latest update document fetch
# ═══════════════════════════════════════════════════════

def _fb_get_update_doc():
    """Cloudflare Worker থেকে latest update document fetch করো"""
    try:
        url = f"{WORKER_URL}/public/update/latest"
        r = requests.get(url, timeout=8)
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            return None
        data = r.json()
        if not data:
            return None
        return data
    except Exception:
        return None

def _apply_patch_from_url(patch_url, new_version):
    """
    URL থেকে patch ZIP download করে extract করো।
    .db files কখনো overwrite হবে না — শুধু .py ও templates/ safe।
    """
    try:
        r = requests.get(patch_url, timeout=60)
        r.raise_for_status()

        #  FIX: mktemp() এর বদলে mkstemp() — race condition নেই
        fd, tmp = tempfile.mkstemp(suffix=".zip")
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(r.content)

            base_dir = os.path.abspath(".")
            with zipfile.ZipFile(tmp, 'r') as zf:
                #  FIX: Path traversal সম্পূর্ণ block — absolute path ও .. উভয়ই
                safe_members = []
                for n in zf.namelist():
                    if n.endswith('.db'):
                        continue
                    resolved = os.path.abspath(os.path.join(base_dir, n))
                    if resolved.startswith(base_dir + os.sep) or resolved == base_dir:
                        safe_members.append(n)
                    else:
                        logging.warning(f"AUTO_UPDATE: unsafe path blocked: {n}")
                zf.extractall(".", members=safe_members)
        finally:
            #  FIX: always cleanup temp file, even on error
            if os.path.exists(tmp):
                os.remove(tmp)

        # Version টা DB তে save করো
        conn = get_db()
        conn.execute("UPDATE settings SET app_version=? WHERE id=1", (new_version,))
        conn.commit()
        conn.close()
        log_action("AUTO_UPDATE", f"Patched to v{new_version}", patch_url)
        return True
    except Exception as e:
        logging.error(f"_apply_patch_from_url error: {e}")
        try:
            log_action("AUTO_UPDATE_ERROR", str(e), patch_url)
        except Exception:
            pass
        return False

def _auto_restart():
    """Patch apply শেষে app কে gracefully restart করো"""
    import threading as _th
    def _do():
        import time as _t
        _t.sleep(2)
        #  FIX: sys এখন top-level import এ আছে — NameError আর হবে না
        os.execv(sys.executable, [sys.executable] + sys.argv)
    _th.Thread(target=_do, daemon=True).start()

def _ver_tuple(v):
    """Version string কে tuple এ convert করো — compare এর জন্য"""
    try:
        return tuple(int(x) for x in str(v).strip().split('.'))
    except Exception:
        return (0,)

@app.route("/system/check_update")
@admin_required
def check_update():
    """
    Client ERP ঘন্টায় একবার এই route call করবে।
    License Panel থেকে নতুন version push হলে:
      1. Firebase থেকে update info নামায়
      2. Target check (all / specific license)
      3. Version compare করে
      4. Patch ZIP download + extract করে
      5. Auto restart নেয়
    DB কখনো touch হয় না।
    """
    try:
        conn = get_db()
        st = conn.execute(
            "SELECT license_key, app_version FROM settings WHERE id=1"
        ).fetchone()
        conn.close()

        current_ver = (st['app_version'] or '1.0.0') if st else '1.0.0'
        license_key = (st['license_key'] or '') if st else ''

        doc = _fb_get_update_doc()
        if not doc:
            return jsonify({"status": "up_to_date", "current": current_ver})

        remote_ver = doc.get('version', '1.0.0')
        target     = doc.get('target', 'all')
        patch_url  = doc.get('patch_url', '')

        # Target check — 'all' হলে সবাই পাবে, নইলে specific license key
        if target != 'all' and target != license_key:
            return jsonify({"status": "not_targeted", "current": current_ver})

        # Version compare
        if _ver_tuple(remote_ver) <= _ver_tuple(current_ver):
            return jsonify({
                "status": "up_to_date",
                "current": current_ver,
                "remote": remote_ver
            })

        if not patch_url:
            return jsonify({"status": "error", "msg": "patch_url missing in Firebase"})

        # Patch apply করো
        success = _apply_patch_from_url(patch_url, remote_ver)
        if success:
            _auto_restart()
            return jsonify({
                "status": "updated",
                "from": current_ver,
                "to": remote_ver
            })
        else:
            return jsonify({"status": "patch_failed", "current": current_ver})

    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)})