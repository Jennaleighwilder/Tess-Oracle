from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse, HTMLResponse
from typing import Dict, Optional, Tuple
import pandas as pd
import geojson
import io
import datetime
import os
import json
import uuid
from pathlib import Path
import hmac
import hashlib
import sqlite3
from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.units import inch

from pydantic import BaseModel

from dotenv import load_dotenv

load_dotenv()

APP_NAME = os.getenv("APP_NAME", "Tess McGill")
APP_VERSION = os.getenv("APP_VERSION", "1.0.0")
APP_API_KEYS = os.getenv("APP_API_KEYS", "")
ORG_API_KEYS = os.getenv("ORG_API_KEYS", "")
MAX_PAGE_SIZE = int(os.getenv("MAX_PAGE_SIZE", "1000"))
ADMIN_API_KEY = os.getenv("ADMIN_API_KEY", "")
DATA_DIR = Path(os.getenv("DATA_DIR", "/Users/jenniferwest/Downloads/files (48)"))
TRACKER_FILE = os.getenv("TRACKER_FILE", "TESS_McGill_Tracker_v3.xlsx")
TRACKER_EXPANDED_FILE = os.getenv("TRACKER_EXPANDED_FILE", "TESS_McGill_Tracker_v3_EXPANDED.xlsx")
BACKTEST_VALIDATION_FILE = os.getenv("BACKTEST_VALIDATION_FILE", "TESS_McGill_Backtest_Validation.xlsx")
BACKTEST_100_FILE = os.getenv("BACKTEST_100_FILE", "TESS_McGill_100_Case_Backtest.xlsx")
SIGNING_SECRET = os.getenv("SIGNING_SECRET", "")
AUDIT_LOG_PATH = Path(os.getenv("AUDIT_LOG_PATH", "/Users/jenniferwest/Downloads/files/audit.log"))
LICENSE_LIMITS = os.getenv("LICENSE_LIMITS", "")
LICENSE_WINDOW = os.getenv("LICENSE_WINDOW", "month").lower()
DB_PATH = Path(os.getenv("DB_PATH", "/Users/jenniferwest/Downloads/files/tess.db"))
LANDING_PATH = Path(os.getenv("LANDING_PATH", "/Users/jenniferwest/Downloads/files/landing/index.html"))

app = FastAPI(title=APP_NAME, version=APP_VERSION)

# --- Sample Data Models (Replace with DB integration) ---
cases = [
    {
        "case_id": "C001",
        "age_range": "15-18",
        "last_seen_date": "2025-12-01",
        "last_seen_geo_coarse": "Hawaii",
        "tribal_affiliation_optional": "Native Hawaiian",
        "status": "missing",
        "visibility": "public",
        "created_at": "2025-12-02",
        "export_allowed": True,
        "export_scope": "aggregate",
        "org_whitelist": []
    }
]

signals = [
    {
        "signal_id": "S001",
        "case_id": "C001",
        "signal_type": "sighting",
        "time_window": "2025-12-01/2025-12-02",
        "geo_window_coarse": "Hawaii",
        "confidence": 0.8,
        "source_role": "witness",
        "created_at": "2025-12-02"
    }
]

aggregates = [
    {
        "cluster_type": "age_range",
        "geo_area_coarse": "Hawaii",
        "time_window": "2025-12",
        "strength": 0.7,
        "count": 1
    }
]

# --- Utility Functions ---
def parse_api_keys() -> Tuple[Dict[str, str], Dict[str, str]]:
    app_keys = {}
    org_keys = {}
    for raw in [k.strip() for k in APP_API_KEYS.split(",") if k.strip()]:
        app_keys[raw] = "public"
    for raw in [k.strip() for k in ORG_API_KEYS.split(",") if k.strip()]:
        if ":" in raw:
            org_id, key = raw.split(":", 1)
            org_id = org_id.strip()
            key = key.strip()
            if org_id and key:
                org_keys[key] = org_id
    return app_keys, org_keys


def parse_license_limits() -> Dict[str, int]:
    limits = {}
    for raw in [k.strip() for k in LICENSE_LIMITS.split(",") if k.strip()]:
        if ":" in raw:
            key, limit = raw.split(":", 1)
            key = key.strip()
            limit = limit.strip()
            if key and limit.isdigit():
                limits[key] = int(limit)
    return limits


APP_KEYS, ORG_KEYS = parse_api_keys()
LICENSE_LIMITS_MAP = parse_license_limits()


def require_api_key(request: Request) -> Optional[str]:
    # If no keys configured, allow requests for local development.
    if not APP_KEYS and not ORG_KEYS:
        request.state.authenticated = True
        request.state.api_key = None
        request.state.org_id = None
        return None
    api_key = request.headers.get("x-api-key")
    if not api_key:
        raise HTTPException(status_code=401, detail="Missing API key")
    if api_key in ORG_KEYS:
        org_id = ORG_KEYS[api_key]
        request.state.authenticated = True
        request.state.api_key = api_key
        request.state.org_id = org_id
        enforce_license_limit(api_key)
        return org_id
    if api_key in APP_KEYS:
        request.state.authenticated = True
        request.state.api_key = api_key
        request.state.org_id = None
        enforce_license_limit(api_key)
        return None
    raise HTTPException(status_code=401, detail="Invalid API key")


def clamp_limit(limit: int) -> int:
    if limit < 1:
        return 1
    return min(limit, MAX_PAGE_SIZE)


def paginate(items, offset: int, limit: int):
    limit = clamp_limit(limit)
    offset = max(offset, 0)
    total = len(items)
    return items[offset: offset + limit], {"total": total, "offset": offset, "limit": limit}


def stream_ndjson(items):
    buf = io.StringIO()
    for row in items:
        buf.write(json.dumps(row))
        buf.write("\n")
    buf.seek(0)
    return buf


def get_provenance(record_count: int, consent_scope: str, request_id: str):
    return {
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "export_time": datetime.datetime.utcnow().isoformat(),
        "schema_version": "1.0",
        "merkle_root": "placeholder_merkle_root",
        "record_count": record_count,
        "consent_scope": consent_scope,
        "request_id": request_id
    }


@app.middleware("http")
async def attach_request_id(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    request.state.request_id = request_id
    request.state.authenticated = False
    request.state.api_key = None
    request.state.org_id = None
    start_time = datetime.datetime.utcnow()
    response = await call_next(request)
    response.headers["x-request-id"] = request_id
    duration_ms = int((datetime.datetime.utcnow() - start_time).total_seconds() * 1000)
    log_audit_event(request, response.status_code, duration_ms)
    return response


@app.get("/health")
def healthcheck():
    return {"status": "ok", "app": APP_NAME, "version": APP_VERSION}


@app.get("/")
def landing_page():
    if LANDING_PATH.exists():
        return FileResponse(str(LANDING_PATH), media_type="text/html")
    return HTMLResponse(content=f"<h1>{APP_NAME}</h1><p>Landing page not configured.</p>")


def require_admin_key(request: Request):
    if not ADMIN_API_KEY:
        return
    admin_key = request.headers.get("x-admin-key")
    if not admin_key or admin_key != ADMIN_API_KEY:
        raise HTTPException(status_code=401, detail="Missing or invalid admin key")


def df_to_records(df: pd.DataFrame):
    df = df.where(pd.notnull(df), None)
    return df.to_dict(orient="records")


def extract_kv_table(df: pd.DataFrame):
    rows = []
    for _, row in df.iterrows():
        if len(row) < 2:
            continue
        key = row.iloc[0]
        val = row.iloc[1]
        if pd.isna(key) and pd.isna(val):
            continue
        rows.append({"label": key, "value": val})
    return rows


def parse_methodology_weights(df: pd.DataFrame):
    weights = {}
    for _, row in df.iterrows():
        label = row.iloc[0]
        points = row.iloc[1] if len(row) > 1 else None
        if isinstance(points, str) and "pts" in points and isinstance(label, str):
            score = points.replace("pts", "").replace("+", "").strip()
            try:
                weights[label.strip()] = int(score)
            except ValueError:
                continue
    return weights


def get_db_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db():
    conn = get_db_conn()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS usage_counters (
            api_key TEXT NOT NULL,
            window TEXT NOT NULL,
            count INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (api_key, window)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_logs (
            id TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL,
            request_id TEXT NOT NULL,
            method TEXT NOT NULL,
            path TEXT NOT NULL,
            status_code INTEGER NOT NULL,
            duration_ms INTEGER NOT NULL,
            org_id TEXT,
            api_key TEXT,
            client TEXT
        )
        """
    )
    conn.commit()
    conn.close()


def get_usage_window(now: datetime.datetime) -> str:
    if LICENSE_WINDOW == "day":
        return now.strftime("%Y-%m-%d")
    if LICENSE_WINDOW == "week":
        return f"{now.strftime('%Y')}-W{now.isocalendar().week}"
    return now.strftime("%Y-%m")


def enforce_license_limit(api_key: str):
    if api_key not in LICENSE_LIMITS_MAP:
        return
    now = datetime.datetime.utcnow()
    window = get_usage_window(now)
    conn = get_db_conn()
    row = conn.execute(
        "SELECT count FROM usage_counters WHERE api_key = ? AND window = ?",
        (api_key, window),
    ).fetchone()
    used = int(row[0]) if row else 0
    if used >= LICENSE_LIMITS_MAP[api_key]:
        conn.close()
        raise HTTPException(status_code=429, detail="License usage limit exceeded")
    if row:
        conn.execute(
            "UPDATE usage_counters SET count = ?, updated_at = ? WHERE api_key = ? AND window = ?",
            (used + 1, now.isoformat(), api_key, window),
        )
    else:
        conn.execute(
            "INSERT INTO usage_counters (api_key, window, count, updated_at) VALUES (?, ?, ?, ?)",
            (api_key, window, 1, now.isoformat()),
        )
    conn.commit()
    conn.close()


def sign_manifest(payload: Dict) -> Dict:
    manifest = payload.copy()
    if not SIGNING_SECRET:
        manifest["signature"] = None
        manifest["signature_alg"] = "none"
        return manifest
    encoded = json.dumps(payload, sort_keys=True).encode("utf-8")
    signature = hmac.new(SIGNING_SECRET.encode("utf-8"), encoded, hashlib.sha256).hexdigest()
    manifest["signature"] = signature
    manifest["signature_alg"] = "hmac-sha256"
    return manifest


def build_manifest(request: Request, record_count: int, export_format: str):
    payload = {
        "request_id": request.state.request_id,
        "timestamp": datetime.datetime.utcnow().isoformat(),
        "endpoint": request.url.path,
        "format": export_format,
        "record_count": record_count,
        "org_id": request.state.org_id,
    }
    return sign_manifest(payload)


def log_audit_event(request: Request, status_code: int, duration_ms: int):
    if not request.state.authenticated:
        return
    event = {
        "timestamp": datetime.datetime.utcnow().isoformat(),
        "request_id": request.state.request_id,
        "method": request.method,
        "path": request.url.path,
        "status_code": status_code,
        "duration_ms": duration_ms,
        "org_id": request.state.org_id,
        "api_key": request.state.api_key,
        "client": request.client.host if request.client else None,
    }
    try:
        AUDIT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event))
            handle.write("\n")
    except Exception:
        pass
    try:
        conn = get_db_conn()
        conn.execute(
            """
            INSERT INTO audit_logs (id, timestamp, request_id, method, path, status_code, duration_ms, org_id, api_key, client)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                event["timestamp"],
                event["request_id"],
                event["method"],
                event["path"],
                event["status_code"],
                event["duration_ms"],
                event["org_id"],
                event["api_key"],
                event["client"],
            ),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def attach_manifest_headers(response, manifest: Dict):
    response.headers["x-export-manifest"] = json.dumps(manifest)
    if manifest.get("signature"):
        response.headers["x-export-signature"] = manifest["signature"]
        response.headers["x-export-signature-alg"] = manifest["signature_alg"]
    return response


def load_engine_data():
    data = {
        "predictions": {},
        "taxonomy": {},
        "scorecard": [],
        "sector_dashboard": [],
        "catalyst_calendar": [],
        "methodology_weights": {},
        "backtest": {},
    }
    status = {"loaded_files": [], "missing_files": [], "errors": []}

    tracker_path = DATA_DIR / TRACKER_FILE
    expanded_path = DATA_DIR / TRACKER_EXPANDED_FILE
    backtest_validation_path = DATA_DIR / BACKTEST_VALIDATION_FILE
    backtest_100_path = DATA_DIR / BACKTEST_100_FILE

    def safe_read_excel(path: Path, sheet_name: str, header=0, skiprows=None):
        return pd.read_excel(path, sheet_name=sheet_name, header=header, skiprows=skiprows)

    if tracker_path.exists():
        try:
            data["predictions"]["active"] = df_to_records(
                safe_read_excel(tracker_path, "Active Predictions", header=0)
            )
            data["taxonomy"]["signals"] = df_to_records(
                safe_read_excel(tracker_path, "Signal Taxonomy", header=1)
            )
            data["scorecard"] = extract_kv_table(
                safe_read_excel(tracker_path, "Score Card", header=None)
            )
            data["sector_dashboard"] = df_to_records(
                safe_read_excel(tracker_path, "Sector Dashboard", header=1)
            )
            data["catalyst_calendar"] = df_to_records(
                safe_read_excel(tracker_path, "Catalyst Calendar", header=1)
            )
            methodology_df = safe_read_excel(tracker_path, "Methodology", header=None)
            data["methodology_weights"] = parse_methodology_weights(methodology_df)
            status["loaded_files"].append(str(tracker_path))
        except Exception as exc:
            status["errors"].append(f"{tracker_path}: {exc}")
    else:
        status["missing_files"].append(str(tracker_path))

    if expanded_path.exists():
        try:
            data["predictions"]["master"] = df_to_records(
                safe_read_excel(expanded_path, "Master Predictions", header=0)
            )
            data["taxonomy"]["signal_categories"] = df_to_records(
                safe_read_excel(expanded_path, "Signal Categories", header=0)
            )
            data["sector_analysis"] = df_to_records(
                safe_read_excel(expanded_path, "Sector Analysis", header=0)
            )
            data["performance_scorecard"] = df_to_records(
                safe_read_excel(expanded_path, "Performance Scorecard", header=0)
            )
            data["catalyst_calendar_expanded"] = df_to_records(
                safe_read_excel(expanded_path, "2026 Catalyst Calendar", header=0)
            )
            status["loaded_files"].append(str(expanded_path))
        except Exception as exc:
            status["errors"].append(f"{expanded_path}: {exc}")
    else:
        status["missing_files"].append(str(expanded_path))

    if backtest_validation_path.exists():
        try:
            data["backtest"]["summary"] = extract_kv_table(
                safe_read_excel(backtest_validation_path, "Backtest Summary", header=None)
            )
            data["backtest"]["detailed"] = df_to_records(
                safe_read_excel(backtest_validation_path, "Detailed Backtest", header=0)
            )
            data["backtest"]["signal_patterns"] = df_to_records(
                safe_read_excel(backtest_validation_path, "Signal Patterns", header=1)
            )
            data["backtest"]["formula_validation"] = df_to_records(
                safe_read_excel(backtest_validation_path, "Formula Validation", header=1)
            )
            data["backtest"]["predictive_power"] = extract_kv_table(
                safe_read_excel(backtest_validation_path, "Predictive Power", header=None)
            )
            status["loaded_files"].append(str(backtest_validation_path))
        except Exception as exc:
            status["errors"].append(f"{backtest_validation_path}: {exc}")
    else:
        status["missing_files"].append(str(backtest_validation_path))

    if backtest_100_path.exists():
        try:
            data["backtest"]["full"] = df_to_records(
                safe_read_excel(backtest_100_path, "Full Backtest (100+ Cases)", header=2)
            )
            data["backtest"]["summary_stats"] = extract_kv_table(
                safe_read_excel(backtest_100_path, "Summary Statistics", header=None)
            )
            data["backtest"]["sector_analysis"] = df_to_records(
                safe_read_excel(backtest_100_path, "Sector Analysis", header=1)
            )
            data["backtest"]["signal_validation"] = df_to_records(
                safe_read_excel(backtest_100_path, "Signal Validation", header=1)
            )
            status["loaded_files"].append(str(backtest_100_path))
        except Exception as exc:
            status["errors"].append(f"{backtest_100_path}: {exc}")
    else:
        status["missing_files"].append(str(backtest_100_path))

    return data, status


ENGINE_DATA, ENGINE_STATUS = load_engine_data()
init_db()


class ScoreRequest(BaseModel):
    signals: list[str] = []


class ScoreResponse(BaseModel):
    score: int
    matched_signals: Dict[str, int]
    unmatched_signals: list[str]


class ManifestVerifyRequest(BaseModel):
    manifest: Dict
    signature: str


class ManifestVerifyResponse(BaseModel):
    valid: bool
    expected_signature: Optional[str]


@app.get("/engine/status")
def engine_status(request: Request):
    require_api_key(request)
    return {"status": ENGINE_STATUS, "data_available": list(ENGINE_DATA.keys())}


@app.post("/engine/score", response_model=ScoreResponse)
def score_signals(payload: ScoreRequest, request: Request):
    require_api_key(request)
    weights = ENGINE_DATA.get("methodology_weights", {})
    matched = {}
    unmatched = []
    total = 0
    for signal in payload.signals:
        if signal in weights:
            matched[signal] = weights[signal]
            total += weights[signal]
        else:
            unmatched.append(signal)
    return {"score": total, "matched_signals": matched, "unmatched_signals": unmatched}


@app.post("/admin/reload")
def reload_engine_data(request: Request):
    require_admin_key(request)
    global ENGINE_DATA, ENGINE_STATUS
    ENGINE_DATA, ENGINE_STATUS = load_engine_data()
    return {"status": "reloaded", "engine_status": ENGINE_STATUS}


@app.get("/engine/predictions/active")
def engine_predictions_active(request: Request):
    require_api_key(request)
    return {"data": ENGINE_DATA.get("predictions", {}).get("active", [])}


@app.get("/engine/predictions/master")
def engine_predictions_master(request: Request):
    require_api_key(request)
    return {"data": ENGINE_DATA.get("predictions", {}).get("master", [])}


@app.get("/engine/scorecard")
def engine_scorecard(request: Request):
    require_api_key(request)
    return {"data": ENGINE_DATA.get("scorecard", [])}


@app.get("/engine/sector-dashboard")
def engine_sector_dashboard(request: Request):
    require_api_key(request)
    return {"data": ENGINE_DATA.get("sector_dashboard", [])}


@app.get("/engine/catalyst-calendar")
def engine_catalyst_calendar(request: Request):
    require_api_key(request)
    return {"data": ENGINE_DATA.get("catalyst_calendar", [])}


@app.get("/engine/weights")
def engine_weights(request: Request):
    require_api_key(request)
    return {"data": ENGINE_DATA.get("methodology_weights", {})}


@app.get("/engine/backtest/summary")
def engine_backtest_summary(request: Request):
    require_api_key(request)
    return {"data": ENGINE_DATA.get("backtest", {}).get("summary", [])}


@app.get("/engine/backtest/detailed")
def engine_backtest_detailed(request: Request):
    require_api_key(request)
    return {"data": ENGINE_DATA.get("backtest", {}).get("detailed", [])}


@app.get("/engine/backtest/full")
def engine_backtest_full(request: Request):
    require_api_key(request)
    return {"data": ENGINE_DATA.get("backtest", {}).get("full", [])}


@app.get("/engine/backtest/predictive-power")
def engine_backtest_predictive_power(request: Request):
    require_api_key(request)
    return {"data": ENGINE_DATA.get("backtest", {}).get("predictive_power", [])}


def detect_column(columns, candidates):
    normalized = {str(col).strip().lower(): col for col in columns}
    for cand in candidates:
        key = cand.strip().lower()
        if key in normalized:
            return normalized[key]
    return None


def normalize_outcome(value: str) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if "hit" in text or "success" in text or "closed" in text:
        return "hit"
    if "miss" in text or "fail" in text or "no deal" in text:
        return "miss"
    return None


def parse_lead_time_months(value: str) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    text = text.replace("months", "month").replace("mos", "month")
    for token in ["month", "months"]:
        text = text.replace(token, "")
    text = text.strip()
    try:
        return float(text)
    except ValueError:
        return None


def build_validation_report():
    rows = ENGINE_DATA.get("backtest", {}).get("full", [])
    if not rows:
        rows = ENGINE_DATA.get("backtest", {}).get("detailed", [])
    if not rows:
        return {"status": "no_backtest_data"}
    columns = rows[0].keys()
    outcome_col = detect_column(columns, ["Outcome", "Result", "Hit", "Status"])
    sector_col = detect_column(columns, ["Sector", "Industry"])
    signal_col = detect_column(columns, ["Signal Type", "Signal", "Pattern"])
    lead_time_col = detect_column(columns, ["Lead Time", "Lead Time (Months)", "Lead Time Months"])
    score_col = detect_column(columns, ["Score", "Confidence Score"])
    cohorts = {"overall": {"hits": 0, "misses": 0, "total": 0}, "by_sector": {}, "by_signal": {}, "by_confidence": {}}
    lead_times = []
    for row in rows:
        outcome = normalize_outcome(row.get(outcome_col)) if outcome_col else None
        if outcome is None:
            continue
        cohorts["overall"]["total"] += 1
        if outcome == "hit":
            cohorts["overall"]["hits"] += 1
        else:
            cohorts["overall"]["misses"] += 1
        if lead_time_col:
            lead_time = parse_lead_time_months(row.get(lead_time_col))
            if lead_time is not None:
                lead_times.append(lead_time)
        if sector_col:
            sector = row.get(sector_col) or "Unknown"
            entry = cohorts["by_sector"].setdefault(sector, {"hits": 0, "misses": 0, "total": 0})
            entry["total"] += 1
            entry["hits"] += 1 if outcome == "hit" else 0
            entry["misses"] += 1 if outcome == "miss" else 0
        if signal_col:
            signal = row.get(signal_col) or "Unknown"
            entry = cohorts["by_signal"].setdefault(signal, {"hits": 0, "misses": 0, "total": 0})
            entry["total"] += 1
            entry["hits"] += 1 if outcome == "hit" else 0
            entry["misses"] += 1 if outcome == "miss" else 0
        if score_col:
            try:
                score = float(row.get(score_col))
            except (TypeError, ValueError):
                score = None
            if score is not None:
                if score >= 85:
                    tier = "85+"
                elif score >= 80:
                    tier = "80-84"
                elif score >= 75:
                    tier = "75-79"
                else:
                    tier = "below-75"
                entry = cohorts["by_confidence"].setdefault(tier, {"hits": 0, "misses": 0, "total": 0})
                entry["total"] += 1
                entry["hits"] += 1 if outcome == "hit" else 0
                entry["misses"] += 1 if outcome == "miss" else 0
    total = cohorts["overall"]["total"]
    hit_rate = round(cohorts["overall"]["hits"] / total * 100, 2) if total else 0.0
    cohorts["overall"]["hit_rate_pct"] = hit_rate
    lead_time_stats = None
    if lead_times:
        lead_time_stats = {
            "min_months": round(min(lead_times), 2),
            "max_months": round(max(lead_times), 2),
            "avg_months": round(sum(lead_times) / len(lead_times), 2),
            "count": len(lead_times),
        }
    return {"status": "ok", "cohorts": cohorts, "lead_time_stats": lead_time_stats, "total_rows": len(rows)}


def build_benchmark():
    detailed = ENGINE_DATA.get("backtest", {}).get("detailed", [])
    full = ENGINE_DATA.get("backtest", {}).get("full", [])
    report = build_validation_report()
    return {
        "status": "ok",
        "validation": report,
        "detailed_count": len(detailed),
        "full_count": len(full),
    }


@app.get("/engine/validation-report")
def engine_validation_report(request: Request):
    require_api_key(request)
    return build_validation_report()


@app.get("/engine/benchmark")
def engine_benchmark(request: Request):
    require_api_key(request)
    return build_benchmark()


@app.get("/admin/usage")
def admin_usage(request: Request):
    require_admin_key(request)
    conn = get_db_conn()
    rows = conn.execute("SELECT api_key, window, count, updated_at FROM usage_counters").fetchall()
    conn.close()
    usage = [
        {"api_key": row[0], "window": row[1], "count": row[2], "updated_at": row[3]}
        for row in rows
    ]
    return {"usage": usage, "limits": LICENSE_LIMITS_MAP, "window_type": LICENSE_WINDOW}


@app.post("/admin/usage/reset")
def admin_usage_reset(request: Request):
    require_admin_key(request)
    conn = get_db_conn()
    conn.execute("DELETE FROM usage_counters")
    conn.commit()
    conn.close()
    return {"status": "reset"}


@app.post("/engine/verify-manifest", response_model=ManifestVerifyResponse)
def engine_verify_manifest(payload: ManifestVerifyRequest, request: Request):
    require_api_key(request)
    encoded = json.dumps(payload.manifest, sort_keys=True).encode("utf-8")
    expected = hmac.new(SIGNING_SECRET.encode("utf-8"), encoded, hashlib.sha256).hexdigest() if SIGNING_SECRET else None
    valid = expected == payload.signature if expected else False
    return {"valid": valid, "expected_signature": expected}


@app.get("/engine/metrics/timeseries")
def engine_timeseries_metrics(request: Request, window: str = "month", smooth: int = 0):
    require_api_key(request)
    rows = ENGINE_DATA.get("backtest", {}).get("full", [])
    if not rows:
        rows = ENGINE_DATA.get("backtest", {}).get("detailed", [])
    if not rows:
        return {"status": "no_backtest_data"}
    columns = rows[0].keys()
    date_col = detect_column(columns, ["Announcement Date", "Deal Date", "Date", "Event Date"])
    outcome_col = detect_column(columns, ["Outcome", "Result", "Hit", "Status"])
    lead_time_col = detect_column(columns, ["Lead Time", "Lead Time (Months)", "Lead Time Months"])
    if not date_col or not outcome_col:
        return {"status": "missing_columns", "date_col": date_col, "outcome_col": outcome_col}
    buckets = {}
    lead_times = []
    for row in rows:
        outcome = normalize_outcome(row.get(outcome_col))
        if outcome is None:
            continue
        date_val = row.get(date_col)
        date_parsed = None
        if isinstance(date_val, datetime.datetime):
            date_parsed = date_val
        else:
            try:
                date_parsed = pd.to_datetime(date_val)
            except Exception:
                date_parsed = None
        if not date_parsed:
            continue
        if window == "week":
            bucket = f"{date_parsed.strftime('%Y')}-W{date_parsed.isocalendar().week}"
        elif window == "quarter":
            quarter = (date_parsed.month - 1) // 3 + 1
            bucket = f"{date_parsed.year}-Q{quarter}"
        else:
            bucket = date_parsed.strftime("%Y-%m")
        entry = buckets.setdefault(bucket, {"hits": 0, "misses": 0, "total": 0})
        entry["total"] += 1
        entry["hits"] += 1 if outcome == "hit" else 0
        entry["misses"] += 1 if outcome == "miss" else 0
        if lead_time_col:
            lead_time = parse_lead_time_months(row.get(lead_time_col))
            if lead_time is not None:
                lead_times.append(lead_time)
    series = []
    for bucket, values in sorted(buckets.items()):
        hit_rate = round(values["hits"] / values["total"] * 100, 2) if values["total"] else 0.0
        series.append({**values, "hit_rate_pct": hit_rate, "period": bucket})
    if smooth and smooth > 1:
        smoothed = []
        for idx, row in enumerate(series):
            start = max(0, idx - smooth + 1)
            window_slice = series[start: idx + 1]
            total = sum(item["total"] for item in window_slice)
            hits = sum(item["hits"] for item in window_slice)
            hit_rate = round(hits / total * 100, 2) if total else 0.0
            smoothed.append({**row, "rolling_hit_rate_pct": hit_rate, "rolling_window": smooth})
        series = smoothed
    distribution = None
    if lead_times:
        bins = {"0-3": 0, "4-6": 0, "7-12": 0, "13-24": 0, "24+": 0}
        for lt in lead_times:
            if lt <= 3:
                bins["0-3"] += 1
            elif lt <= 6:
                bins["4-6"] += 1
            elif lt <= 12:
                bins["7-12"] += 1
            elif lt <= 24:
                bins["13-24"] += 1
            else:
                bins["24+"] += 1
        distribution = bins
    return {"status": "ok", "window": window, "series": series, "lead_time_distribution": distribution}


@app.get("/reports/tenant/summary")
def tenant_summary_report(request: Request, format: str = "json"):
    org_id = require_api_key(request)
    report = {
        "org_id": org_id,
        "scorecard": ENGINE_DATA.get("scorecard", []),
        "predictions_active": ENGINE_DATA.get("predictions", {}).get("active", []),
        "benchmark": build_benchmark(),
    }
    if format == "pdf":
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=LETTER, leftMargin=0.8 * inch, rightMargin=0.8 * inch, topMargin=0.8 * inch, bottomMargin=0.8 * inch)
        styles = getSampleStyleSheet()
        title_style = ParagraphStyle("TitleBrand", parent=styles["Title"], textColor=colors.HexColor("#0A1128"), fontSize=26, spaceAfter=6)
        subtitle_style = ParagraphStyle("SubtitleBrand", parent=styles["BodyText"], textColor=colors.HexColor("#D4AF37"), fontSize=12, spaceAfter=18)
        heading_style = ParagraphStyle("HeadingBrand", parent=styles["Heading2"], textColor=colors.HexColor("#0A1128"), spaceBefore=14, spaceAfter=6)
        body_style = ParagraphStyle("BodyBrand", parent=styles["BodyText"], textColor=colors.HexColor("#1A1A1D"), leading=14)
        elements = []
        elements.append(Paragraph("TESS - THE M&A ORACLE", title_style))
        elements.append(Paragraph("See Tomorrow's Deals Today", subtitle_style))
        elements.append(Paragraph(f"Tenant Report: {org_id or 'General Access'}", body_style))
        elements.append(Paragraph(datetime.datetime.utcnow().strftime("%B %d, %Y"), body_style))
        elements.append(Spacer(1, 0.25 * inch))

        elements.append(Paragraph("Executive Summary", heading_style))
        summary_text = "This report summarizes current predictions, backtest performance, and benchmark metrics derived from the TESS engine."
        elements.append(Paragraph(summary_text, body_style))
        elements.append(Spacer(1, 0.2 * inch))

        elements.append(Paragraph("Performance Scorecard", heading_style))
        score_rows = [["Metric", "Value"]]
        for item in report["scorecard"]:
            score_rows.append([str(item.get("label", "")), str(item.get("value", ""))])
        score_table = Table(score_rows, colWidths=[3.5 * inch, 2.5 * inch])
        score_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0A1128")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        elements.append(score_table)
        elements.append(Spacer(1, 0.2 * inch))

        elements.append(Paragraph("Benchmark Highlights", heading_style))
        benchmark = report["benchmark"]
        benchmark_rows = [["Metric", "Value"]]
        for key, value in benchmark.items():
            if key == "validation":
                continue
            benchmark_rows.append([key.replace("_", " ").title(), str(value)])
        benchmark_table = Table(benchmark_rows, colWidths=[3.5 * inch, 2.5 * inch])
        benchmark_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1A1A1D")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ]
            )
        )
        elements.append(benchmark_table)
        elements.append(Spacer(1, 0.2 * inch))

        elements.append(Paragraph("Active Predictions Snapshot", heading_style))
        predictions = report["predictions_active"][:15]
        pred_rows = [["ID", "Target", "Sector", "Score", "Confidence", "Timeframe"]]
        for row in predictions:
            pred_rows.append(
                [
                    str(row.get("ID", "")),
                    str(row.get("Target", "")),
                    str(row.get("Sector", "")),
                    str(row.get("Score", "")),
                    str(row.get("Confidence", "")),
                    str(row.get("Predicted Timeframe", "")),
                ]
            )
        pred_table = Table(pred_rows, colWidths=[0.8 * inch, 1.6 * inch, 1.2 * inch, 0.7 * inch, 1.0 * inch, 1.2 * inch])
        pred_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0A1128")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ]
            )
        )
        elements.append(pred_table)

        doc.build(elements)
        buf.seek(0)
        return StreamingResponse(buf, media_type="application/pdf")
    if format == "csv":
        buf = io.StringIO()
        buf.write("section,key,value\n")
        for item in report["scorecard"]:
            buf.write(f"scorecard,{item.get('label')},{item.get('value')}\n")
        for key, value in report["benchmark"].items():
            if key == "validation":
                continue
            buf.write(f"benchmark,{key},{value}\n")
        buf.seek(0)
        return StreamingResponse(buf, media_type="text/csv")
    return report


@app.get("/reports/tenant/exports")
def tenant_export_report(request: Request, format: str = "json"):
    org_id = require_api_key(request)
    conn = get_db_conn()
    rows = conn.execute(
        "SELECT timestamp, request_id, path, status_code, duration_ms FROM audit_logs WHERE org_id = ? ORDER BY timestamp DESC LIMIT 200",
        (org_id,),
    ).fetchall()
    conn.close()
    exports = [
        {"timestamp": row[0], "request_id": row[1], "path": row[2], "status_code": row[3], "duration_ms": row[4]}
        for row in rows
    ]
    if format == "csv":
        buf = io.StringIO()
        buf.write("timestamp,request_id,path,status_code,duration_ms\n")
        for row in exports:
            buf.write(f"{row['timestamp']},{row['request_id']},{row['path']},{row['status_code']},{row['duration_ms']}\n")
        buf.seek(0)
        return StreamingResponse(buf, media_type="text/csv")
    return {"org_id": org_id, "recent_exports": exports}


@app.get("/admin/audit/search")
def admin_audit_search(request: Request, org_id: Optional[str] = None, start: Optional[str] = None, end: Optional[str] = None, limit: int = 200):
    require_admin_key(request)
    limit = clamp_limit(limit)
    clauses = []
    params = []
    if org_id:
        clauses.append("org_id = ?")
        params.append(org_id)
    if start:
        clauses.append("timestamp >= ?")
        params.append(start)
    if end:
        clauses.append("timestamp <= ?")
        params.append(end)
    where = " AND ".join(clauses)
    query = "SELECT timestamp, request_id, path, status_code, duration_ms, org_id, api_key FROM audit_logs"
    if where:
        query += f" WHERE {where}"
    query += " ORDER BY timestamp DESC LIMIT ?"
    params.append(limit)
    conn = get_db_conn()
    rows = conn.execute(query, tuple(params)).fetchall()
    conn.close()
    results = [
        {
            "timestamp": row[0],
            "request_id": row[1],
            "path": row[2],
            "status_code": row[3],
            "duration_ms": row[4],
            "org_id": row[5],
            "api_key": row[6],
        }
        for row in rows
    ]
    return {"results": results, "count": len(results)}

# --- Export Endpoints ---
@app.get("/exports/public/cases")
def export_public_cases(request: Request, format: Optional[str] = "json", offset: int = 0, limit: int = 200):
    require_api_key(request)
    filtered = [c for c in cases if c["visibility"] == "public" and c["export_allowed"]]
    paged, paging = paginate(filtered, offset, limit)
    df = pd.DataFrame(filtered)
    provenance = get_provenance(len(paged), "aggregate", request.state.request_id)
    manifest = build_manifest(request, len(paged), format)
    if format == "json":
        return {"provenance": provenance, "paging": paging, "manifest": manifest, "data": paged}
    elif format == "csv":
        df = pd.DataFrame(paged)
        buf = io.StringIO()
        df.to_csv(buf, index=False)
        buf.seek(0)
        response = StreamingResponse(buf, media_type="text/csv")
        return attach_manifest_headers(response, manifest)
    elif format == "parquet":
        df = pd.DataFrame(paged)
        buf = io.BytesIO()
        df.to_parquet(buf, index=False)
        buf.seek(0)
        response = StreamingResponse(buf, media_type="application/octet-stream")
        return attach_manifest_headers(response, manifest)
    elif format == "geojson":
        features = [geojson.Feature(geometry=None, properties=row) for row in paged]
        response = JSONResponse(content=geojson.FeatureCollection(features))
        return attach_manifest_headers(response, manifest)
    elif format == "ndjson":
        buf = stream_ndjson(paged)
        response = StreamingResponse(buf, media_type="application/x-ndjson")
        return attach_manifest_headers(response, manifest)
    else:
        raise HTTPException(status_code=400, detail="Unsupported format")

@app.get("/exports/public/signals")
def export_public_signals(request: Request, format: Optional[str] = "json", offset: int = 0, limit: int = 200):
    require_api_key(request)
    paged, paging = paginate(signals, offset, limit)
    df = pd.DataFrame(paged)
    provenance = get_provenance(len(paged), "aggregate", request.state.request_id)
    manifest = build_manifest(request, len(paged), format)
    if format == "json":
        return {"provenance": provenance, "paging": paging, "manifest": manifest, "data": paged}
    elif format == "csv":
        buf = io.StringIO()
        df.to_csv(buf, index=False)
        buf.seek(0)
        response = StreamingResponse(buf, media_type="text/csv")
        return attach_manifest_headers(response, manifest)
    elif format == "parquet":
        buf = io.BytesIO()
        df.to_parquet(buf, index=False)
        buf.seek(0)
        response = StreamingResponse(buf, media_type="application/octet-stream")
        return attach_manifest_headers(response, manifest)
    elif format == "geojson":
        features = [geojson.Feature(geometry=None, properties=row) for row in paged]
        response = JSONResponse(content=geojson.FeatureCollection(features))
        return attach_manifest_headers(response, manifest)
    elif format == "ndjson":
        buf = stream_ndjson(paged)
        response = StreamingResponse(buf, media_type="application/x-ndjson")
        return attach_manifest_headers(response, manifest)
    else:
        raise HTTPException(status_code=400, detail="Unsupported format")

@app.get("/exports/public/aggregates")
def export_public_aggregates(request: Request, format: Optional[str] = "json", offset: int = 0, limit: int = 200):
    require_api_key(request)
    paged, paging = paginate(aggregates, offset, limit)
    df = pd.DataFrame(paged)
    provenance = get_provenance(len(paged), "aggregate", request.state.request_id)
    manifest = build_manifest(request, len(paged), format)
    if format == "json":
        return {"provenance": provenance, "paging": paging, "manifest": manifest, "data": paged}
    elif format == "csv":
        buf = io.StringIO()
        df.to_csv(buf, index=False)
        buf.seek(0)
        response = StreamingResponse(buf, media_type="text/csv")
        return attach_manifest_headers(response, manifest)
    elif format == "parquet":
        buf = io.BytesIO()
        df.to_parquet(buf, index=False)
        buf.seek(0)
        response = StreamingResponse(buf, media_type="application/octet-stream")
        return attach_manifest_headers(response, manifest)
    elif format == "geojson":
        features = [geojson.Feature(geometry=None, properties=row) for row in paged]
        response = JSONResponse(content=geojson.FeatureCollection(features))
        return attach_manifest_headers(response, manifest)
    elif format == "ndjson":
        buf = stream_ndjson(paged)
        response = StreamingResponse(buf, media_type="application/x-ndjson")
        return attach_manifest_headers(response, manifest)
    else:
        raise HTTPException(status_code=400, detail="Unsupported format")

# --- Consent-Scoped Endpoints (Stub) ---
@app.get("/exports/consent/{org_id}/cases")
def export_consent_cases(request: Request, org_id: str, format: Optional[str] = "json", offset: int = 0, limit: int = 200):
    requester_org = require_api_key(request)
    if requester_org != org_id:
        raise HTTPException(status_code=403, detail="Org mismatch for API key")
    filtered = [c for c in cases if c["export_allowed"] and (not c["org_whitelist"] or org_id in c["org_whitelist"])]
    paged, paging = paginate(filtered, offset, limit)
    df = pd.DataFrame(paged)
    provenance = get_provenance(len(paged), "org_specific", request.state.request_id)
    manifest = build_manifest(request, len(paged), format)
    if format == "json":
        return {"provenance": provenance, "paging": paging, "manifest": manifest, "data": paged}
    # ...other formats as above...
    return {"provenance": provenance, "paging": paging, "manifest": manifest, "data": paged}

@app.get("/exports/consent/{org_id}/signals")
def export_consent_signals(request: Request, org_id: str, format: Optional[str] = "json", offset: int = 0, limit: int = 200):
    requester_org = require_api_key(request)
    if requester_org != org_id:
        raise HTTPException(status_code=403, detail="Org mismatch for API key")
    paged, paging = paginate(signals, offset, limit)
    df = pd.DataFrame(paged)
    provenance = get_provenance(len(paged), "org_specific", request.state.request_id)
    manifest = build_manifest(request, len(paged), format)
    if format == "json":
        return {"provenance": provenance, "paging": paging, "manifest": manifest, "data": paged}
    # ...other formats as above...
    return {"provenance": provenance, "paging": paging, "manifest": manifest, "data": paged}

# --- Push Config Endpoint (Stub) ---
@app.post("/exports/push/register")
def register_push(request: Request):
    require_api_key(request)
    # TODO: Implement push registration logic
    return {"status": "registered", "details": "Push config received"}

# --- Feedback Endpoint ---
@app.post("/exports/feedback")
def export_feedback(request: Request):
    require_api_key(request)
    # TODO: Implement feedback recording
    return {"status": "received", "details": "Feedback recorded"}

# --- Error Handling ---
@app.exception_handler(Exception)
def global_exception_handler(request: Request, exc: Exception):
    return JSONResponse(status_code=500, content={"error": str(exc)})
