import csv
import json
import math
import os
import re
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import openpyxl

from backend.tools import _effective_workspace, _infer_file_type, _resolve_safe_path

os.environ.setdefault("MPLBACKEND", "Agg")

VALID_REPORT_PERIODS = ("daily", "weekly", "monthly")
DEFAULT_RAW_DIR = "raw_data"
DEFAULT_WAREHOUSE_REL = "analytics/sales_warehouse.db"

_REGION_MAP = {
    "mien bac": "Miền Bắc",
    "miền bắc": "Miền Bắc",
    "north": "Miền Bắc",
    "hn": "Miền Bắc",
    "mien trung": "Miền Trung",
    "miền trung": "Miền Trung",
    "central": "Miền Trung",
    "dn": "Miền Trung",
    "mien nam": "Miền Nam",
    "miền nam": "Miền Nam",
    "south": "Miền Nam",
    "hcm": "Miền Nam",
}

_STATUS_MAP = {
    "completed": "completed",
    "done": "completed",
    "paid": "completed",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "refunded": "cancelled",
    "pending": "pending",
    "processing": "pending",
}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _normalize_whitespace(val: Any) -> str:
    return re.sub(r"\s+", " ", str(val or "").strip())


def _normalize_region(val: Any) -> str:
    cleaned = _normalize_whitespace(val)
    if not cleaned:
        return "Khác"
    return _REGION_MAP.get(cleaned.lower(), cleaned)


def _normalize_status(val: Any) -> Optional[str]:
    cleaned = _normalize_whitespace(val).lower()
    return _STATUS_MAP.get(cleaned)


def _parse_iso_date(raw: Any) -> Optional[str]:
    text = _normalize_whitespace(raw)
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


@contextmanager
def _warehouse_conn(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA journal_mode=WAL;")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def ensure_warehouse_schema(db_path: Path) -> None:
    """Create relational analytics warehouse tables with Foreign Keys, CHECK constraints, and indexes."""
    with _warehouse_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS customers (
                customer_id TEXT PRIMARY KEY,
                full_name TEXT NOT NULL,
                region TEXT NOT NULL,
                segment TEXT NOT NULL DEFAULT 'SMB',
                email TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS products (
                product_id TEXT PRIMARY KEY,
                product_name TEXT NOT NULL,
                category TEXT NOT NULL,
                unit_price REAL NOT NULL CHECK(unit_price > 0),
                unit_cost REAL NOT NULL CHECK(unit_cost >= 0)
            );

            CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY,
                order_date TEXT NOT NULL,
                customer_id TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('completed', 'cancelled', 'pending')),
                channel TEXT NOT NULL DEFAULT 'Direct',
                FOREIGN KEY(customer_id) REFERENCES customers(customer_id)
            );

            CREATE TABLE IF NOT EXISTS order_items (
                order_id TEXT NOT NULL,
                line_no INTEGER NOT NULL,
                product_id TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK(quantity > 0),
                unit_price REAL NOT NULL CHECK(unit_price > 0),
                discount_pct REAL NOT NULL DEFAULT 0.0 CHECK(discount_pct >= 0.0 AND discount_pct <= 1.0),
                PRIMARY KEY(order_id, line_no),
                FOREIGN KEY(order_id) REFERENCES orders(order_id) ON DELETE CASCADE,
                FOREIGN KEY(product_id) REFERENCES products(product_id)
            );

            CREATE TABLE IF NOT EXISTS etl_runs (
                run_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                status TEXT NOT NULL,
                sources_json TEXT NOT NULL DEFAULT '[]',
                loaded_customers INTEGER NOT NULL DEFAULT 0,
                loaded_products INTEGER NOT NULL DEFAULT 0,
                loaded_orders INTEGER NOT NULL DEFAULT 0,
                loaded_items INTEGER NOT NULL DEFAULT 0,
                rejected_rows INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS etl_rejects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                source_file TEXT NOT NULL,
                row_ref TEXT NOT NULL,
                reason TEXT NOT NULL,
                raw_payload TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_orders_date ON orders(order_date);
            CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);
            CREATE INDEX IF NOT EXISTS idx_items_product ON order_items(product_id);
            CREATE INDEX IF NOT EXISTS idx_rejects_run ON etl_rejects(run_id);
            """
        )


def seed_sample_raw_sources(
    workspace_override: Optional[Path] = None,
    raw_dir: str = DEFAULT_RAW_DIR,
) -> Dict[str, Any]:
    """Generate realistic multi-source dirty data (JSON + Excel + CSV) spanning 60 days for ETL & KPI demos."""
    ws = _effective_workspace(workspace_override)
    raw_root = _resolve_safe_path(raw_dir, workspace_override=ws)
    raw_root.mkdir(parents=True, exist_ok=True)

    # 1. JSON source: customers_raw.json (with messy regions, whitespace, duplicate, and invalid empty row)
    customers_rows = [
        {"customer_id": "CUST-001", "full_name": "  Công ty Minh Khôi  ", "region": "mien bac", "segment": "Enterprise", "email": "ops@minhkhoi.vn", "created_at": "2026-01-10"},
        {"customer_id": "CUST-001", "full_name": "Công ty Minh Khôi (Bản mới)", "region": "MIỀN BẮC", "segment": "Enterprise", "email": "ops@minhkhoi.vn", "created_at": "2026-01-10"},
        {"customer_id": "CUST-002", "full_name": "Tập đoàn Sài Gòn Tech", "region": "hcm", "segment": "Enterprise", "email": "data@sgtech.vn", "created_at": "2026-01-14"},
        {"customer_id": "CUST-003", "full_name": "Đà Nẵng Retail Co.", "region": "mien trung", "segment": "Mid-Market", "email": "it@dnretail.vn", "created_at": "2026-02-02"},
        {"customer_id": "CUST-004", "full_name": "Hà Nội Logistics", "region": "North", "segment": "Mid-Market", "email": "bi@hnlog.vn", "created_at": "2026-02-11"},
        {"customer_id": "CUST-005", "full_name": "VinaMed Clinic", "region": "south", "segment": "SMB", "email": "admin@vinamed.vn", "created_at": "2026-03-01"},
        {"customer_id": "CUST-006", "full_name": "Huế Edu Group", "region": "Central", "segment": "SMB", "email": "finance@hueedu.vn", "created_at": "2026-03-15"},
        {"customer_id": "CUST-007", "full_name": "Bắc Ninh Manufacturing", "region": "hn", "segment": "Enterprise", "email": "erp@bnmfg.vn", "created_at": "2026-04-04"},
        {"customer_id": "CUST-008", "full_name": "Cần Thơ Agri Export", "region": "Miền Nam", "segment": "Mid-Market", "email": "sales@ctagri.vn", "created_at": "2026-04-20"},
        {"customer_id": "", "full_name": "Khách thiếu mã", "region": "Miền Bắc", "segment": "SMB", "email": "", "created_at": "2026-05-01"},
    ]
    cust_file = raw_root / "customers_raw.json"
    cust_file.write_text(json.dumps(customers_rows, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2. Excel source: products_raw.xlsx (with duplicate SKU and invalid negative-price row)
    wb = openpyxl.Workbook()
    sheet = wb.active
    sheet.title = "Products"
    sheet.append(["product_id", "product_name", "category", "unit_price", "unit_cost"])
    products_rows = [
        ["PROD-01", "AI Edge Server Node", "AI Hardware", 2400.0, 1550.0],
        ["PROD-02", "Local LLM Appliance", "AI Hardware", 1850.0, 1180.0],
        ["PROD-03", "Enterprise RAG License", "AI Software", 950.0, 210.0],
        ["PROD-04", "SQL Analytics Suite", "AI Software", 680.0, 140.0],
        ["PROD-05", "On-Prem Deployment Pack", "Services", 1200.0, 480.0],
        ["PROD-06", "LAN Security Hardening", "Services", 750.0, 290.0],
        ["PROD-04", "SQL Analytics Suite Pro", "ai software", 720.0, 150.0],  # duplicate -> latest wins
        ["PROD-BAD", "Sản phẩm lỗi giá âm", "Services", -100.0, 50.0],  # rejected
    ]
    for row in products_rows:
        sheet.append(row)
    prod_file = raw_root / "products_raw.xlsx"
    wb.save(prod_file)

    # 3. CSV source: orders_raw.csv (60 days of realistic orders + dirty rows: bad date, negative qty, orphan FK, duplicate line)
    anchor = date.today()
    customer_ids = ["CUST-001", "CUST-002", "CUST-003", "CUST-004", "CUST-005", "CUST-006", "CUST-007", "CUST-008"]
    product_specs = [
        ("PROD-01", 2400.0),
        ("PROD-02", 1850.0),
        ("PROD-03", 950.0),
        ("PROD-04", 720.0),
        ("PROD-05", 1200.0),
        ("PROD-06", 750.0),
    ]
    channels = ["Direct", "Partner", "Online"]

    order_rows: List[Dict[str, Any]] = []
    for i in range(60):
        day = anchor - timedelta(days=59 - i)
        # 2 orders on most days -> ~120 order line items across 2+ months
        for slot in range(2):
            idx = i * 2 + slot
            oid = f"ORD-{idx + 1001}"
            cid = customer_ids[(idx * 3 + slot) % len(customer_ids)]
            pid, base_price = product_specs[(idx + slot * 2) % len(product_specs)]
            qty = ((idx + 1) % 4) + 1
            discount = 0.05 if idx % 5 == 0 else (0.10 if idx % 11 == 0 else 0.0)
            status_raw = "CANCELLED" if idx % 13 == 0 else ("Pending" if idx % 17 == 0 else "Completed")
            # Mix date formats intentionally so ETL proves date normalization
            if idx % 3 == 0:
                date_str = day.strftime("%d/%m/%Y")
            elif idx % 3 == 1:
                date_str = day.strftime("%Y/%m/%d")
            else:
                date_str = day.strftime("%Y-%m-%d")

            order_rows.append(
                {
                    "order_id": oid,
                    "line_no": 1,
                    "order_date": date_str,
                    "customer_id": cid,
                    "product_id": pid,
                    "quantity": qty,
                    "unit_price": base_price,
                    "discount_pct": discount,
                    "status": status_raw,
                    "channel": channels[idx % len(channels)],
                }
            )
            # Add a second line item every 3rd order
            if idx % 3 == 0:
                pid2, base_price2 = product_specs[(idx + 1) % len(product_specs)]
                order_rows.append(
                    {
                        "order_id": oid,
                        "line_no": 2,
                        "order_date": date_str,
                        "customer_id": cid,
                        "product_id": pid2,
                        "quantity": 1,
                        "unit_price": base_price2,
                        "discount_pct": 0.0,
                        "status": status_raw,
                        "channel": channels[idx % len(channels)],
                    }
                )

    # Inject 4 realistic dirty rows to test data-quality quarantine (etl_rejects)
    order_rows.extend(
        [
            {
                "order_id": "ORD-1001",
                "line_no": 1,
                "order_date": anchor.strftime("%Y-%m-%d"),
                "customer_id": "CUST-001",
                "product_id": "PROD-01",
                "quantity": 2,
                "unit_price": 2400.0,
                "discount_pct": 0.0,
                "status": "completed",
                "channel": "Direct",
            },  # duplicate order line
            {
                "order_id": "ORD-BAD-DATE",
                "line_no": 1,
                "order_date": "2026-99-99",
                "customer_id": "CUST-002",
                "product_id": "PROD-02",
                "quantity": 1,
                "unit_price": 1850.0,
                "discount_pct": 0.0,
                "status": "completed",
                "channel": "Online",
            },
            {
                "order_id": "ORD-BAD-QTY",
                "line_no": 1,
                "order_date": anchor.strftime("%Y-%m-%d"),
                "customer_id": "CUST-003",
                "product_id": "PROD-03",
                "quantity": -3,
                "unit_price": 950.0,
                "discount_pct": 0.0,
                "status": "completed",
                "channel": "Direct",
            },
            {
                "order_id": "ORD-ORPHAN-CUST",
                "line_no": 1,
                "order_date": anchor.strftime("%Y-%m-%d"),
                "customer_id": "CUST-999",
                "product_id": "PROD-01",
                "quantity": 1,
                "unit_price": 2400.0,
                "discount_pct": 0.0,
                "status": "completed",
                "channel": "Partner",
            },
        ]
    )

    ord_file = raw_root / "orders_raw.csv"
    fieldnames = [
        "order_id",
        "line_no",
        "order_date",
        "customer_id",
        "product_id",
        "quantity",
        "unit_price",
        "discount_pct",
        "status",
        "channel",
    ]
    with ord_file.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(order_rows)

    return {
        "ok": True,
        "raw_dir": raw_root.relative_to(ws).as_posix(),
        "files": [
            cust_file.relative_to(ws).as_posix(),
            prod_file.relative_to(ws).as_posix(),
            ord_file.relative_to(ws).as_posix(),
        ],
    }


def run_etl_pipeline(
    workspace_override: Optional[Path] = None,
    raw_dir: str = DEFAULT_RAW_DIR,
    warehouse_rel: str = DEFAULT_WAREHOUSE_REL,
    auto_seed: bool = False,
) -> Dict[str, Any]:
    """Extract multi-source raw files (JSON + Excel + CSV), clean/quarantine dirty rows, and load idempotently into SQLite."""
    ws = _effective_workspace(workspace_override)
    raw_root = _resolve_safe_path(raw_dir, workspace_override=ws)
    db_path = _resolve_safe_path(warehouse_rel, workspace_override=ws)

    cust_file = raw_root / "customers_raw.json"
    prod_file = raw_root / "products_raw.xlsx"
    ord_file = raw_root / "orders_raw.csv"

    seeded = False
    if auto_seed and not (cust_file.exists() and prod_file.exists() and ord_file.exists()):
        seed_sample_raw_sources(workspace_override=ws, raw_dir=raw_dir)
        seeded = True

    missing_sources = [p.name for p in (cust_file, prod_file, ord_file) if not p.exists()]
    if missing_sources:
        raise FileNotFoundError(
            f"Thiếu file dữ liệu nguồn trong '{raw_dir}': {', '.join(missing_sources)}. "
            "Bật auto_seed=True để tạo bộ dữ liệu mẫu đa nguồn."
        )

    ensure_warehouse_schema(db_path)
    run_id = f"etl-{uuid.uuid4().hex[:10]}"
    started_at = _now_iso()
    rejects: List[Tuple[str, str, str, str]] = []  # (source_file, row_ref, reason, raw_payload)

    # ---- 1. Extract & Clean Customers (JSON) ----
    raw_customers = json.loads(cust_file.read_text(encoding="utf-8-sig"))
    if not isinstance(raw_customers, list):
        raise ValueError("File customers_raw.json phải là danh sách JSON array.")
    clean_customers: Dict[str, Dict[str, str]] = {}
    for idx, row in enumerate(raw_customers, start=1):
        if not isinstance(row, dict):
            rejects.append(("customers_raw.json", f"item#{idx}", "Bản ghi không phải JSON object", str(row)[:300]))
            continue
        cid = _normalize_whitespace(row.get("customer_id")).upper()
        name = _normalize_whitespace(row.get("full_name"))
        if not cid or not name:
            rejects.append(("customers_raw.json", f"item#{idx}", "Thiếu customer_id hoặc full_name", json.dumps(row, ensure_ascii=False)[:300]))
            continue
        if cid in clean_customers:
            rejects.append(("customers_raw.json", f"item#{idx}", f"Trùng khóa customer_id '{cid}' (ghi đè bằng bản mới nhất)", json.dumps(row, ensure_ascii=False)[:300]))
        clean_customers[cid] = {
            "customer_id": cid,
            "full_name": name,
            "region": _normalize_region(row.get("region")),
            "segment": _normalize_whitespace(row.get("segment")) or "SMB",
            "email": _normalize_whitespace(row.get("email")).lower(),
            "created_at": _parse_iso_date(row.get("created_at")) or date.today().isoformat(),
        }

    # ---- 2. Extract & Clean Products (Excel .xlsx) ----
    wb = openpyxl.load_workbook(prod_file, read_only=True, data_only=True)
    try:
        sheet = wb.active
        rows_iter = sheet.iter_rows(values_only=True)
        headers = [_normalize_whitespace(h).lower() for h in next(rows_iter, ())]
        clean_products: Dict[str, Dict[str, Any]] = {}
        for idx, vals in enumerate(rows_iter, start=2):
            row_dict = {headers[i]: (vals[i] if i < len(vals) else None) for i in range(len(headers))}
            pid = _normalize_whitespace(row_dict.get("product_id")).upper()
            pname = _normalize_whitespace(row_dict.get("product_name"))
            cat = _normalize_whitespace(row_dict.get("category")).title() or "General"
            try:
                price = float(row_dict.get("unit_price"))
                cost = float(row_dict.get("unit_cost") or 0.0)
            except (TypeError, ValueError):
                rejects.append(("products_raw.xlsx", f"row#{idx}", "unit_price/unit_cost không phải số hợp lệ", json.dumps(row_dict, ensure_ascii=False, default=str)[:300]))
                continue
            if (
                not pid
                or not pname
                or not math.isfinite(price)
                or not math.isfinite(cost)
                or price <= 0
                or cost < 0
            ):
                rejects.append(("products_raw.xlsx", f"row#{idx}", "Thiếu mã/tên sản phẩm hoặc giá âm/NaN/Inf không hợp lệ", json.dumps(row_dict, ensure_ascii=False, default=str)[:300]))
                continue
            if pid in clean_products:
                rejects.append(("products_raw.xlsx", f"row#{idx}", f"Trùng product_id '{pid}' (cập nhật bản mới nhất)", json.dumps(row_dict, ensure_ascii=False, default=str)[:300]))
            clean_products[pid] = {
                "product_id": pid,
                "product_name": pname,
                "category": cat,
                "unit_price": round(price, 2),
                "unit_cost": round(cost, 2),
            }
    finally:
        wb.close()

    # ---- 3. Extract & Clean Orders + Order Items (CSV) ----
    clean_orders: Dict[str, Dict[str, str]] = {}
    clean_items: Dict[Tuple[str, int], Dict[str, Any]] = {}
    with ord_file.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for idx, row in enumerate(reader, start=2):
            oid = _normalize_whitespace(row.get("order_id")).upper()
            cid = _normalize_whitespace(row.get("customer_id")).upper()
            pid = _normalize_whitespace(row.get("product_id")).upper()
            iso_date = _parse_iso_date(row.get("order_date"))
            status = _normalize_status(row.get("status"))
            channel = _normalize_whitespace(row.get("channel")).title() or "Direct"
            try:
                line_no = int(_normalize_whitespace(row.get("line_no") or "1"))
                qty = int(_normalize_whitespace(row.get("quantity")))
                unit_price = float(_normalize_whitespace(row.get("unit_price")))
                discount_pct = float(_normalize_whitespace(row.get("discount_pct") or "0"))
            except (TypeError, ValueError):
                rejects.append(("orders_raw.csv", f"row#{idx}", "Lỗi kiểu số ở line_no/quantity/unit_price/discount_pct", json.dumps(row, ensure_ascii=False)[:300]))
                continue

            if not oid or not iso_date:
                rejects.append(("orders_raw.csv", f"row#{idx}", f"Thiếu order_id hoặc ngày không hợp lệ ('{row.get('order_date')}')", json.dumps(row, ensure_ascii=False)[:300]))
                continue
            if not status:
                rejects.append(("orders_raw.csv", f"row#{idx}", f"Trạng thái đơn không hợp lệ ('{row.get('status')}')", json.dumps(row, ensure_ascii=False)[:300]))
                continue
            if (
                qty <= 0
                or not math.isfinite(unit_price)
                or not math.isfinite(discount_pct)
                or unit_price <= 0
                or not (0.0 <= discount_pct <= 1.0)
                or line_no <= 0
            ):
                rejects.append(("orders_raw.csv", f"row#{idx}", "Giá trị quantity/unit_price/discount_pct ngoài miền hợp lệ hoặc NaN/Inf", json.dumps(row, ensure_ascii=False)[:300]))
                continue
            if cid not in clean_customers:
                rejects.append(("orders_raw.csv", f"row#{idx}", f"Vi phạm khóa ngoại: customer_id '{cid}' không tồn tại", json.dumps(row, ensure_ascii=False)[:300]))
                continue
            if pid not in clean_products:
                rejects.append(("orders_raw.csv", f"row#{idx}", f"Vi phạm khóa ngoại: product_id '{pid}' không tồn tại", json.dumps(row, ensure_ascii=False)[:300]))
                continue

            item_key = (oid, line_no)
            if item_key in clean_items:
                rejects.append(("orders_raw.csv", f"row#{idx}", f"Trùng dòng đơn hàng ({oid}, line {line_no}) — bỏ qua bản trùng", json.dumps(row, ensure_ascii=False)[:300]))
                continue

            clean_orders[oid] = {
                "order_id": oid,
                "order_date": iso_date,
                "customer_id": cid,
                "status": status,
                "channel": channel,
            }
            clean_items[item_key] = {
                "order_id": oid,
                "line_no": line_no,
                "product_id": pid,
                "quantity": qty,
                "unit_price": round(unit_price, 2),
                "discount_pct": round(discount_pct, 4),
            }

    # ---- 4. Idempotent Load into SQLite Warehouse ----
    finished_at = _now_iso()
    sources_rel = [
        cust_file.relative_to(ws).as_posix(),
        prod_file.relative_to(ws).as_posix(),
        ord_file.relative_to(ws).as_posix(),
    ]
    with _warehouse_conn(db_path) as conn:
        for c in clean_customers.values():
            conn.execute(
                """
                INSERT INTO customers (customer_id, full_name, region, segment, email, created_at)
                VALUES (:customer_id, :full_name, :region, :segment, :email, :created_at)
                ON CONFLICT(customer_id) DO UPDATE SET
                    full_name=excluded.full_name,
                    region=excluded.region,
                    segment=excluded.segment,
                    email=excluded.email,
                    created_at=excluded.created_at
                """,
                c,
            )
        for p in clean_products.values():
            conn.execute(
                """
                INSERT INTO products (product_id, product_name, category, unit_price, unit_cost)
                VALUES (:product_id, :product_name, :category, :unit_price, :unit_cost)
                ON CONFLICT(product_id) DO UPDATE SET
                    product_name=excluded.product_name,
                    category=excluded.category,
                    unit_price=excluded.unit_price,
                    unit_cost=excluded.unit_cost
                """,
                p,
            )
        for o in clean_orders.values():
            conn.execute(
                """
                INSERT INTO orders (order_id, order_date, customer_id, status, channel)
                VALUES (:order_id, :order_date, :customer_id, :status, :channel)
                ON CONFLICT(order_id) DO UPDATE SET
                    order_date=excluded.order_date,
                    customer_id=excluded.customer_id,
                    status=excluded.status,
                    channel=excluded.channel
                """,
                o,
            )
        for it in clean_items.values():
            conn.execute(
                """
                INSERT INTO order_items (order_id, line_no, product_id, quantity, unit_price, discount_pct)
                VALUES (:order_id, :line_no, :product_id, :quantity, :unit_price, :discount_pct)
                ON CONFLICT(order_id, line_no) DO UPDATE SET
                    product_id=excluded.product_id,
                    quantity=excluded.quantity,
                    unit_price=excluded.unit_price,
                    discount_pct=excluded.discount_pct
                """,
                it,
            )
        conn.execute(
            """
            INSERT INTO etl_runs (
                run_id, started_at, finished_at, status, sources_json,
                loaded_customers, loaded_products, loaded_orders, loaded_items, rejected_rows
            )
            VALUES (?, ?, ?, 'ok', ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                started_at,
                finished_at,
                json.dumps(sources_rel, ensure_ascii=False),
                len(clean_customers),
                len(clean_products),
                len(clean_orders),
                len(clean_items),
                len(rejects),
            ),
        )
        for src_file, row_ref, reason, raw_payload in rejects:
            conn.execute(
                """
                INSERT INTO etl_rejects (run_id, source_file, row_ref, reason, raw_payload, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, src_file, row_ref, reason, raw_payload, finished_at),
            )

    return {
        "ok": True,
        "run_id": run_id,
        "seeded_sample_data": seeded,
        "warehouse_path": db_path.relative_to(ws).as_posix(),
        "sources": sources_rel,
        "loaded": {
            "customers": len(clean_customers),
            "products": len(clean_products),
            "orders": len(clean_orders),
            "order_items": len(clean_items),
        },
        "rejected_rows": len(rejects),
        "reject_samples": [
            {"source_file": r[0], "row_ref": r[1], "reason": r[2]} for r in rejects[:10]
        ],
    }


def _period_sql_expr(period: str) -> str:
    if period == "daily":
        return "o.order_date"
    if period == "weekly":
        return "strftime('%Y-W%W', o.order_date)"
    if period == "monthly":
        return "substr(o.order_date, 1, 7)"
    raise ValueError(f"Chu kỳ báo cáo không hợp lệ: '{period}' (chỉ hỗ trợ daily, weekly, monthly).")


def compute_kpi_report(
    workspace_override: Optional[Path] = None,
    period: str = "monthly",
    warehouse_rel: str = DEFAULT_WAREHOUSE_REL,
) -> Dict[str, Any]:
    """Run relational SQL KPI analytics (JOIN + CTE + Window Functions: LAG, RANK, Rolling SUM, Revenue Share)."""
    period_clean = (period or "monthly").strip().lower()
    period_expr = _period_sql_expr(period_clean)
    ws = _effective_workspace(workspace_override)
    db_path = _resolve_safe_path(warehouse_rel, workspace_override=ws)
    if not db_path.exists():
        raise FileNotFoundError(
            f"Chưa có kho dữ liệu '{warehouse_rel}'. Hãy chạy ETL pipeline trước."
        )

    trend_sql = f"""
    WITH order_revenue AS (
        SELECT
            o.order_id,
            o.order_date,
            {period_expr} AS period_key,
            o.status,
            SUM(oi.quantity * oi.unit_price * (1.0 - oi.discount_pct)) AS net_revenue,
            SUM(oi.quantity * (oi.unit_price * (1.0 - oi.discount_pct) - p.unit_cost)) AS gross_profit,
            SUM(oi.quantity) AS units_sold
        FROM orders o
        JOIN order_items oi ON oi.order_id = o.order_id
        JOIN products p ON p.product_id = oi.product_id
        GROUP BY o.order_id
    ),
    period_agg AS (
        SELECT
            period_key,
            COUNT(*) AS total_orders,
            SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed_orders,
            SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled_orders,
            ROUND(SUM(CASE WHEN status = 'completed' THEN net_revenue ELSE 0.0 END), 2) AS net_revenue,
            ROUND(SUM(CASE WHEN status = 'completed' THEN gross_profit ELSE 0.0 END), 2) AS gross_profit,
            SUM(CASE WHEN status = 'completed' THEN units_sold ELSE 0 END) AS units_sold
        FROM order_revenue
        GROUP BY period_key
    )
    SELECT
        period_key,
        total_orders,
        completed_orders,
        cancelled_orders,
        ROUND(100.0 * cancelled_orders / NULLIF(total_orders, 0), 2) AS cancel_rate_pct,
        net_revenue,
        gross_profit,
        ROUND(100.0 * gross_profit / NULLIF(net_revenue, 0), 2) AS gross_margin_pct,
        ROUND(net_revenue / NULLIF(completed_orders, 0), 2) AS aov,
        LAG(net_revenue) OVER (ORDER BY period_key) AS prev_revenue,
        ROUND(
            100.0 * (net_revenue - LAG(net_revenue) OVER (ORDER BY period_key))
            / NULLIF(LAG(net_revenue) OVER (ORDER BY period_key), 0),
            2
        ) AS growth_pct,
        ROUND(
            SUM(net_revenue) OVER (ORDER BY period_key ROWS BETWEEN 6 PRECEDING AND CURRENT ROW),
            2
        ) AS rolling_7p_revenue
    FROM period_agg
    ORDER BY period_key ASC;
    """

    top_products_sql = """
    WITH prod_sales AS (
        SELECT
            p.category,
            p.product_id,
            p.product_name,
            SUM(oi.quantity) AS units_sold,
            ROUND(SUM(oi.quantity * oi.unit_price * (1.0 - oi.discount_pct)), 2) AS net_revenue,
            ROUND(SUM(oi.quantity * (oi.unit_price * (1.0 - oi.discount_pct) - p.unit_cost)), 2) AS gross_profit
        FROM orders o
        JOIN order_items oi ON oi.order_id = o.order_id
        JOIN products p ON p.product_id = oi.product_id
        WHERE o.status = 'completed'
        GROUP BY p.category, p.product_id, p.product_name
    ),
    ranked AS (
        SELECT
            category,
            product_id,
            product_name,
            units_sold,
            net_revenue,
            gross_profit,
            RANK() OVER (PARTITION BY category ORDER BY net_revenue DESC) AS category_rank
        FROM prod_sales
    )
    SELECT *
    FROM ranked
    WHERE category_rank <= 3
    ORDER BY category ASC, category_rank ASC;
    """

    region_sql = """
    WITH reg_agg AS (
        SELECT
            c.region,
            COUNT(DISTINCT o.order_id) AS completed_orders,
            COUNT(DISTINCT c.customer_id) AS active_customers,
            ROUND(SUM(oi.quantity * oi.unit_price * (1.0 - oi.discount_pct)), 2) AS net_revenue
        FROM orders o
        JOIN customers c ON c.customer_id = o.customer_id
        JOIN order_items oi ON oi.order_id = o.order_id
        WHERE o.status = 'completed'
        GROUP BY c.region
    )
    SELECT
        region,
        completed_orders,
        active_customers,
        net_revenue,
        ROUND(100.0 * net_revenue / NULLIF(SUM(net_revenue) OVER (), 0), 2) AS revenue_share_pct
    FROM reg_agg
    ORDER BY net_revenue DESC;
    """

    top_customers_sql = """
    WITH cust_ltv AS (
        SELECT
            c.customer_id,
            c.full_name,
            c.region,
            c.segment,
            COUNT(DISTINCT o.order_id) AS completed_orders,
            ROUND(SUM(oi.quantity * oi.unit_price * (1.0 - oi.discount_pct)), 2) AS net_revenue
        FROM orders o
        JOIN customers c ON c.customer_id = o.customer_id
        JOIN order_items oi ON oi.order_id = o.order_id
        WHERE o.status = 'completed'
        GROUP BY c.customer_id, c.full_name, c.region, c.segment
    )
    SELECT
        customer_id,
        full_name,
        region,
        segment,
        completed_orders,
        net_revenue,
        DENSE_RANK() OVER (ORDER BY net_revenue DESC) AS ltv_rank
    FROM cust_ltv
    ORDER BY ltv_rank ASC
    LIMIT 5;
    """

    with _warehouse_conn(db_path) as conn:
        trend_rows = [dict(r) for r in conn.execute(trend_sql).fetchall()]
        top_products = [dict(r) for r in conn.execute(top_products_sql).fetchall()]
        regions = [dict(r) for r in conn.execute(region_sql).fetchall()]
        top_customers = [dict(r) for r in conn.execute(top_customers_sql).fetchall()]
        latest_etl_row = conn.execute(
            "SELECT * FROM etl_runs ORDER BY finished_at DESC LIMIT 1"
        ).fetchone()
        latest_etl = dict(latest_etl_row) if latest_etl_row else None

    total_revenue = round(sum(float(r.get("net_revenue") or 0.0) for r in trend_rows), 2)
    total_profit = round(sum(float(r.get("gross_profit") or 0.0) for r in trend_rows), 2)
    total_orders = sum(int(r.get("total_orders") or 0) for r in trend_rows)
    completed_orders = sum(int(r.get("completed_orders") or 0) for r in trend_rows)
    cancelled_orders = sum(int(r.get("cancelled_orders") or 0) for r in trend_rows)
    latest_period = trend_rows[-1] if trend_rows else None

    return {
        "ok": True,
        "period": period_clean,
        "generated_at": _now_iso(),
        "warehouse_path": db_path.relative_to(ws).as_posix(),
        "headline": {
            "total_net_revenue": total_revenue,
            "total_gross_profit": total_profit,
            "gross_margin_pct": round(100.0 * total_profit / total_revenue, 2) if total_revenue else 0.0,
            "total_orders": total_orders,
            "completed_orders": completed_orders,
            "cancelled_orders": cancelled_orders,
            "cancel_rate_pct": round(100.0 * cancelled_orders / total_orders, 2) if total_orders else 0.0,
            "overall_aov": round(total_revenue / completed_orders, 2) if completed_orders else 0.0,
            "latest_period": latest_period,
        },
        "trend": trend_rows,
        "top_products_by_category": top_products,
        "regions": regions,
        "top_customers": top_customers,
        "latest_etl": latest_etl,
        "sql_queries": {
            "trend_cte_window": trend_sql.strip(),
            "top_products_rank": top_products_sql.strip(),
            "region_share": region_sql.strip(),
        },
    }


def _render_kpi_chart(kpi: Dict[str, Any], chart_path: Path) -> bool:
    """Render a 2-panel Matplotlib KPI chart (Revenue Trend + Regional Share) offline."""
    try:
        import matplotlib.pyplot as plt
    except Exception:
        return False

    trend = kpi.get("trend") or []
    regions = kpi.get("regions") or []
    if not trend:
        return False

    chart_path.parent.mkdir(parents=True, exist_ok=True)
    # Limit daily x-axis to last 14 periods so labels remain clean and legible
    display_trend = trend[-14:]
    labels = [str(r["period_key"]) for r in display_trend]
    revenues = [float(r.get("net_revenue") or 0.0) for r in display_trend]
    profits = [float(r.get("gross_profit") or 0.0) for r in display_trend]

    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), dpi=130)
    ax1, ax2 = axes

    ax1.bar(labels, revenues, color="#2563eb", alpha=0.85, label="Doanh thu thuần")
    ax1.plot(labels, profits, color="#10b981", marker="o", linewidth=2, label="Lợi nhuận gộp")
    ax1.set_title(f"Xu hướng Doanh thu & Lợi nhuận ({kpi['period'].upper()})")
    ax1.set_ylabel("USD")
    ax1.tick_params(axis="x", rotation=35, labelsize=8)
    ax1.grid(axis="y", linestyle="--", alpha=0.35)
    ax1.legend(fontsize=8)

    if regions:
        reg_labels = [str(r["region"]) for r in regions]
        reg_vals = [float(r.get("net_revenue") or 0.0) for r in regions]
        bars = ax2.barh(reg_labels, reg_vals, color=["#0ea5e9", "#6366f1", "#f59e0b"][: len(reg_labels)])
        ax2.invert_yaxis()
        ax2.set_title("Doanh thu theo Khu vực")
        ax2.set_xlabel("USD")
        ax2.grid(axis="x", linestyle="--", alpha=0.35)
        for bar, r in zip(bars, regions):
            share = r.get("revenue_share_pct") or 0.0
            ax2.text(
                bar.get_width(),
                bar.get_y() + bar.get_height() / 2,
                f" {share:.1f}%",
                va="center",
                fontsize=8,
            )
    else:
        ax2.text(0.5, 0.5, "Chưa có dữ liệu khu vực", ha="center", va="center")
        ax2.axis("off")

    fig.tight_layout()
    fig.savefig(str(chart_path), format="png")
    plt.close(fig)
    return chart_path.exists()


def _format_markdown_report(kpi: Dict[str, Any], chart_rel: Optional[str]) -> str:
    h = kpi["headline"]
    latest = h.get("latest_period") or {}
    period_vn = {"daily": "Theo Ngày", "weekly": "Theo Tuần", "monthly": "Theo Tháng"}.get(
        kpi["period"], kpi["period"]
    )
    lines: List[str] = [
        f"# Báo Cáo KPI Kinh Doanh Tự Động ({period_vn})",
        "",
        f"- **Thời điểm tạo:** `{kpi['generated_at']}`",
        f"- **Kho dữ liệu quan hệ:** `{kpi['warehouse_path']}`",
        f"- **Chu kỳ phân tích:** `{kpi['period']}`",
        "",
        "## 1. Tổng quan chỉ số (Executive Summary)",
        "",
        "| Chỉ số | Giá trị |",
        "| :--- | ---: |",
        f"| Tổng doanh thu thuần (Net Revenue) | **${h['total_net_revenue']:,.2f}** |",
        f"| Tổng lợi nhuận gộp (Gross Profit) | **${h['total_gross_profit']:,.2f}** ({h['gross_margin_pct']:.2f}%) |",
        f"| Tổng số đơn hàng | **{h['total_orders']}** (Hoàn tất: {h['completed_orders']} / Hủy: {h['cancelled_orders']}) |",
        f"| Tỷ lệ hủy đơn | **{h['cancel_rate_pct']:.2f}%** |",
        f"| Giá trị đơn trung bình (AOV) | **${h['overall_aov']:,.2f}** |",
    ]
    if latest:
        growth_str = f"{latest['growth_pct']:+.2f}%" if latest.get("growth_pct") is not None else "N/A (kỳ đầu)"
        lines.append(
            f"| Kỳ gần nhất (`{latest['period_key']}`) | **${float(latest['net_revenue']):,.2f}** (Tăng trưởng: **{growth_str}**) |"
        )

    if chart_rel:
        lines.extend(["", "## 2. Biểu đồ trực quan", "", f"![Biểu đồ KPI]({chart_rel})"])

    lines.extend(
        [
            "",
            "## 3. Xu hướng theo kỳ (CTE + Window Functions: LAG & Rolling 7-Period)",
            "",
            "| Kỳ | Đơn hoàn tất | Tỷ lệ hủy | Doanh thu ($) | Lợi nhuận ($) | AOV ($) | Tăng trưởng (%) | Rolling 7 kỳ ($) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for row in (kpi.get("trend") or [])[-15:]:
        g = f"{row['growth_pct']:+.2f}%" if row.get("growth_pct") is not None else "—"
        lines.append(
            f"| `{row['period_key']}` | {row['completed_orders']} | {row['cancel_rate_pct']:.1f}% | "
            f"{float(row['net_revenue']):,.2f} | {float(row['gross_profit']):,.2f} | "
            f"{float(row['aov'] or 0):,.2f} | {g} | {float(row['rolling_7p_revenue'] or 0):,.2f} |"
        )

    lines.extend(
        [
            "",
            "## 4. Phân bổ Doanh thu theo Khu vực (`SUM() OVER ()`)",
            "",
            "| Khu vực | Đơn hoàn tất | Khách hoạt động | Doanh thu ($) | Tỷ trọng (%) |",
            "| :--- | ---: | ---: | ---: | ---: |",
        ]
    )
    for reg in kpi.get("regions") or []:
        lines.append(
            f"| {reg['region']} | {reg['completed_orders']} | {reg['active_customers']} | "
            f"{float(reg['net_revenue']):,.2f} | **{float(reg['revenue_share_pct'] or 0):.2f}%** |"
        )

    lines.extend(
        [
            "",
            "## 5. Top Sản phẩm theo Danh mục (`RANK() OVER PARTITION BY category`)",
            "",
            "| Danh mục | Hạng | Mã SP | Tên sản phẩm | SL bán | Doanh thu ($) |",
            "| :--- | :---: | :--- | :--- | ---: | ---: |",
        ]
    )
    for prod in kpi.get("top_products_by_category") or []:
        lines.append(
            f"| {prod['category']} | #{prod['category_rank']} | `{prod['product_id']}` | "
            f"{prod['product_name']} | {prod['units_sold']} | {float(prod['net_revenue']):,.2f} |"
        )

    latest_etl = kpi.get("latest_etl")
    if latest_etl:
        lines.extend(
            [
                "",
                "## 6. Kiểm toán chất lượng dữ liệu ETL gần nhất",
                "",
                f"- **ETL Run ID:** `{latest_etl['run_id']}` (`{latest_etl['finished_at']}`)",
                f"- **Đã nạp sạch:** {latest_etl['loaded_customers']} khách hàng, {latest_etl['loaded_products']} sản phẩm, "
                f"{latest_etl['loaded_orders']} đơn hàng ({latest_etl['loaded_items']} dòng chi tiết).",
                f"- **Bản ghi bẩn đã cách ly (`etl_rejects`):** **{latest_etl['rejected_rows']}** dòng.",
            ]
        )

    return "\n".join(lines) + "\n"


def _write_docx_report(kpi: Dict[str, Any], docx_path: Path, chart_path: Optional[Path]) -> None:
    from docx import Document
    from docx.shared import Inches

    h = kpi["headline"]
    period_vn = {"daily": "Theo Ngày", "weekly": "Theo Tuần", "monthly": "Theo Tháng"}.get(
        kpi["period"], kpi["period"]
    )
    doc = Document()
    doc.add_heading(f"Báo Cáo KPI Kinh Doanh Tự Động ({period_vn})", level=0)
    doc.add_paragraph(
        f"Thời điểm tạo: {kpi['generated_at']} | Kho dữ liệu: {kpi['warehouse_path']}"
    )

    doc.add_heading("1. Tổng quan chỉ số (Executive Summary)", level=1)
    summary_table = doc.add_table(rows=1, cols=2)
    summary_table.style = "Light Grid Accent 1"
    summary_table.rows[0].cells[0].text = "Chỉ số"
    summary_table.rows[0].cells[1].text = "Giá trị"
    metrics = [
        ("Tổng doanh thu thuần", f"${h['total_net_revenue']:,.2f}"),
        ("Tổng lợi nhuận gộp", f"${h['total_gross_profit']:,.2f} ({h['gross_margin_pct']:.2f}%)"),
        ("Đơn hoàn tất / Tổng đơn", f"{h['completed_orders']} / {h['total_orders']} (Hủy: {h['cancel_rate_pct']:.2f}%)"),
        ("Giá trị đơn trung bình (AOV)", f"${h['overall_aov']:,.2f}"),
    ]
    for label, val in metrics:
        row_cells = summary_table.add_row().cells
        row_cells[0].text = label
        row_cells[1].text = val

    if chart_path and chart_path.exists():
        doc.add_heading("2. Biểu đồ xu hướng & Khu vực", level=1)
        doc.add_picture(str(chart_path), width=Inches(6.2))

    doc.add_heading("3. Bảng xu hướng theo kỳ (JOIN + CTE + Window Functions)", level=1)
    trend_rows = (kpi.get("trend") or [])[-12:]
    t_table = doc.add_table(rows=1, cols=6)
    t_table.style = "Light Grid Accent 1"
    for idx, title in enumerate(["Kỳ", "Đơn hoàn tất", "Doanh thu ($)", "Lợi nhuận ($)", "Tăng trưởng", "Rolling 7 kỳ ($)"]):
        t_table.rows[0].cells[idx].text = title
    for r in trend_rows:
        rc = t_table.add_row().cells
        rc[0].text = str(r["period_key"])
        rc[1].text = str(r["completed_orders"])
        rc[2].text = f"{float(r['net_revenue']):,.2f}"
        rc[3].text = f"{float(r['gross_profit']):,.2f}"
        rc[4].text = f"{r['growth_pct']:+.2f}%" if r.get("growth_pct") is not None else "—"
        rc[5].text = f"{float(r['rolling_7p_revenue'] or 0):,.2f}"

    doc.add_heading("4. Phân bổ theo Khu vực", level=1)
    r_table = doc.add_table(rows=1, cols=4)
    r_table.style = "Light Grid Accent 1"
    for idx, title in enumerate(["Khu vực", "Đơn hoàn tất", "Doanh thu ($)", "Tỷ trọng (%)"]):
        r_table.rows[0].cells[idx].text = title
    for reg in kpi.get("regions") or []:
        rc = r_table.add_row().cells
        rc[0].text = str(reg["region"])
        rc[1].text = str(reg["completed_orders"])
        rc[2].text = f"{float(reg['net_revenue']):,.2f}"
        rc[3].text = f"{float(reg['revenue_share_pct'] or 0):.2f}%"

    latest_etl = kpi.get("latest_etl")
    if latest_etl:
        doc.add_heading("5. Chất lượng dữ liệu ETL", level=1)
        doc.add_paragraph(
            f"Run {latest_etl['run_id']}: Nạp sạch {latest_etl['loaded_customers']} khách hàng, "
            f"{latest_etl['loaded_products']} sản phẩm, {latest_etl['loaded_orders']} đơn hàng "
            f"({latest_etl['loaded_items']} dòng). Đã cách ly {latest_etl['rejected_rows']} dòng lỗi vào etl_rejects."
        )

    docx_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".crew_docx_", suffix=".docx", dir=str(docx_path.parent))
    os.close(fd)
    try:
        doc.save(tmp_name)
        os.replace(tmp_name, docx_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def generate_periodic_report(
    workspace_override: Optional[Path] = None,
    period: str = "monthly",
    formats: Sequence[str] = ("md", "docx"),
    warehouse_rel: str = DEFAULT_WAREHOUSE_REL,
    raw_dir: str = DEFAULT_RAW_DIR,
    auto_etl: bool = True,
    auto_seed: bool = True,
    include_chart: bool = True,
    output_dir: str = "reports",
) -> Dict[str, Any]:
    """End-to-end periodic report generator: optional ETL -> SQL KPI -> Chart -> Markdown/Word artifacts."""
    period_clean = (period or "monthly").strip().lower()
    _period_sql_expr(period_clean)  # validate period upfront
    ws = _effective_workspace(workspace_override)

    etl_result: Optional[Dict[str, Any]] = None
    db_path = _resolve_safe_path(warehouse_rel, workspace_override=ws)
    if auto_etl or not db_path.exists():
        etl_result = run_etl_pipeline(
            workspace_override=ws,
            raw_dir=raw_dir,
            warehouse_rel=warehouse_rel,
            auto_seed=auto_seed,
        )

    kpi = compute_kpi_report(workspace_override=ws, period=period_clean, warehouse_rel=warehouse_rel)
    stamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
    out_folder = _resolve_safe_path(f"{output_dir.strip('/')}/{period_clean}", workspace_override=ws)
    out_folder.mkdir(parents=True, exist_ok=True)

    artifacts: List[Dict[str, Any]] = []
    chart_path: Optional[Path] = None
    chart_rel_for_md: Optional[str] = None
    if include_chart:
        candidate_chart = out_folder / f"kpi_chart_{period_clean}_{stamp}.png"
        if _render_kpi_chart(kpi, candidate_chart):
            chart_path = candidate_chart
            chart_rel_for_md = candidate_chart.name
            st = candidate_chart.stat()
            artifacts.append(
                {
                    "filename": candidate_chart.name,
                    "path": candidate_chart.relative_to(ws).as_posix(),
                    "size_bytes": st.st_size,
                    "file_type": _infer_file_type(candidate_chart.name),
                }
            )

    norm_formats = {str(f).strip().lower().lstrip(".") for f in formats if str(f).strip()}
    if not norm_formats:
        norm_formats = {"md"}

    if "md" in norm_formats:
        md_path = out_folder / f"report_{period_clean}_{stamp}.md"
        md_text = _format_markdown_report(kpi, chart_rel=chart_rel_for_md)
        fd, tmp_md = tempfile.mkstemp(prefix=".crew_md_", dir=str(out_folder))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(md_text)
            os.replace(tmp_md, md_path)
        except Exception:
            try:
                os.unlink(tmp_md)
            except OSError:
                pass
            raise
        st = md_path.stat()
        artifacts.append(
            {
                "filename": md_path.name,
                "path": md_path.relative_to(ws).as_posix(),
                "size_bytes": st.st_size,
                "file_type": _infer_file_type(md_path.name),
            }
        )

    if "docx" in norm_formats:
        docx_path = out_folder / f"report_{period_clean}_{stamp}.docx"
        _write_docx_report(kpi, docx_path, chart_path=chart_path)
        st = docx_path.stat()
        artifacts.append(
            {
                "filename": docx_path.name,
                "path": docx_path.relative_to(ws).as_posix(),
                "size_bytes": st.st_size,
                "file_type": _infer_file_type(docx_path.name),
            }
        )

    return {
        "ok": True,
        "period": period_clean,
        "generated_at": kpi["generated_at"],
        "headline": kpi["headline"],
        "etl": etl_result,
        "artifacts": artifacts,
    }
