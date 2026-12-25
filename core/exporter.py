"""
Universal Account Ledger Exporter.
Converts accounts.txt into standard CSV, JSON, and Bitwarden/1Password importable vaults.
"""
import csv
import io
import json
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Any

from core.locks import atomic_write_text_safe, interprocess_file_lock


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_csv_cell(val: Any) -> str:
    """Neutralize Excel/Sheets formula injection while leaving ordinary credentials intact."""
    s = str(val or "")
    if s and s[0] in _CSV_FORMULA_PREFIXES:
        return "'" + s
    return s


_GENERIC_LEDGER_DIRS = frozenset({"results", "result", "data", "output", "outputs", "tmp", "temp"})
_SITE_CONTAINER_DIRS = frozenset({"results", "sites", "output", "outputs", "data"})


def _load_sidecar_accounts_meta(filepath: Path) -> Dict[str, Any]:
    meta_path = filepath.with_name("accounts_meta.json")
    if not meta_path.is_file():
        return {"by_key": {}, "by_email": {}, "by_site": {}}
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                "by_key": raw.get("by_key") if isinstance(raw.get("by_key"), dict) else {},
                "by_email": raw.get("by_email") if isinstance(raw.get("by_email"), dict) else {},
                "by_site": raw.get("by_site") if isinstance(raw.get("by_site"), dict) else {},
            }
    except Exception:
        pass
    return {"by_key": {}, "by_email": {}, "by_site": {}}


def resolve_site_meta(meta_map: Dict[str, Any], email_low: str, username: str) -> Dict[str, Any] | None:
    """Pick the correct per-site record when an email was reused across sites."""
    by_site = meta_map.get("by_site") if isinstance(meta_map, dict) else None
    if not isinstance(by_site, dict) or not username:
        return None
    matches: List[Dict[str, Any]] = []
    for site, bucket in by_site.items():
        if not isinstance(bucket, dict):
            continue
        rec = bucket.get(email_low)
        if isinstance(rec, dict) and str(rec.get("username") or "").strip() == username:
            matches.append({
                "site": str(site),
                "created_at": str(rec.get("created_at") or ""),
                "username": username,
            })
    return matches[0] if len(matches) == 1 else None


def _infer_site_from_ledger_path(filepath: Path) -> str:
    """Infer site slug from per-site subdir layouts (e.g. results/<site>/accounts.txt or <site>-register/results/accounts.txt)."""
    try:
        parent = filepath.parent
        p_name = parent.name.strip()
        p_low = p_name.lower()
        gp = parent.parent
        gp_name = gp.name.strip() if gp else ""
        gp_low = gp_name.lower()
        if p_low and p_low not in _GENERIC_LEDGER_DIRS and gp_low in _SITE_CONTAINER_DIRS:
            return p_low.replace("-", "_")
        if p_low in ("results", "output", "data") and gp_low.endswith("-register"):
            slug = gp_low[: -len("-register")].strip("-_ ")
            if slug:
                return slug.replace("-", "_")
    except Exception:
        pass
    return ""


def parse_accounts_file(filepath: Path) -> List[Dict[str, str]]:
    """Parse 'email----password----username[----api_key]' accounts file with site/created_at attribution."""
    accounts = []
    if not filepath.exists():
        return accounts

    meta_map = _load_sidecar_accounts_meta(filepath)
    by_key = meta_map.get("by_key") or {}
    by_email = meta_map.get("by_email") or {}
    dir_site = _infer_site_from_ledger_path(filepath)

    with open(filepath, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "----" not in line:
                continue
            parts = line.split("----", 3)
            email = parts[0].strip() if len(parts) > 0 else ""
            pwd = parts[1].strip() if len(parts) > 1 else ""
            user = parts[2].strip() if len(parts) > 2 else ""
            api_key = parts[3].strip() if len(parts) > 3 else ""
            # Backward-compat for legacy 3-col lines where api_key was stored in pwd
            if not api_key and pwd.startswith(("sk-", "gsk_", "rk_", "api_")):
                api_key = pwd
            email_low = email.lower()
            meta_rec = (
                (by_key.get(f"{email_low}|{api_key}") if api_key else None)
                or resolve_site_meta(meta_map, email_low, user)
                or by_email.get(email_low)
            )
            site = ""
            created_at = ""
            if isinstance(meta_rec, dict):
                site = str(meta_rec.get("site") or "").strip().lower().replace("-", "_")
                created_at = str(meta_rec.get("created_at") or "").strip()
            if not site:
                site = dir_site
            accounts.append({
                "email": email,
                "password": pwd,
                "username": user,
                "api_key": api_key,
                "site": site,
                "created_at": created_at,
            })
    return accounts


def export_to_csv(accounts: List[Dict[str, str]], out_path: Path):
    """Export accounts as a clean CSV with standard headers (cross-process locked atomic write)."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["email", "password", "username", "api_key", "exported_at"], lineterminator="\n")
    writer.writeheader()
    now = datetime.now().isoformat()
    for acc in accounts:
        writer.writerow({
            "email": _safe_csv_cell(acc.get("email", "")),
            "password": _safe_csv_cell(acc.get("password", "")),
            "username": _safe_csv_cell(acc.get("username", "")),
            "api_key": _safe_csv_cell(acc.get("api_key", "")),
            "exported_at": now
        })
    with interprocess_file_lock(out_path):
        atomic_write_text_safe(out_path, buf.getvalue())


def export_to_json(accounts: List[Dict[str, str]], out_path: Path):
    """Export accounts as structured JSON (cross-process locked atomic write)."""
    now = datetime.now().isoformat()
    data = {
        "metadata": {
            "total_accounts": len(accounts),
            "exported_at": now
        },
        "accounts": accounts
    }
    with interprocess_file_lock(out_path):
        atomic_write_text_safe(out_path, json.dumps(data, ensure_ascii=False, indent=2))


def export_to_bitwarden(accounts: List[Dict[str, str]], out_path: Path):
    """
    Export accounts matching official Bitwarden / 1Password import specification (cross-process locked atomic write):
    folder,favorite,type,name,notes,fields,reprompt,login_uri,login_username,login_password,login_totp
    """
    fieldnames = [
        "folder", "favorite", "type", "name", "notes", "fields",
        "reprompt", "login_uri", "login_username", "login_password", "login_totp"
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for acc in accounts:
        name = acc["email"].split("@")[1] if "@" in acc["email"] else "RegisterHub Account"
        api_k = acc.get("api_key", "")
        note_extra = f" | API Key: {api_k}" if api_k else ""
        writer.writerow({
            "folder": "RegisterHub",
            "favorite": "0",
            "type": "login",
            "name": _safe_csv_cell(name),
            "notes": _safe_csv_cell(f"Generated by RegisterHub on {datetime.now().strftime('%Y-%m-%d')}{note_extra}"),
            "fields": "",
            "reprompt": "0",
            "login_uri": "",
            "login_username": _safe_csv_cell(acc["email"] or acc["username"]),
            "login_password": _safe_csv_cell(acc["password"]),
            "login_totp": ""
        })
    with interprocess_file_lock(out_path):
        atomic_write_text_safe(out_path, buf.getvalue())


def run_export(fmt: str = "csv", input_file: str = "results/accounts.txt", out_dir: str = "results") -> Path:
    """Run export CLI orchestrator."""
    fmt_clean = str(fmt or "").lower().strip()
    if fmt_clean not in ("csv", "json", "bitwarden"):
        raise ValueError(f"Unsupported export format: {fmt!r} (expected one of: csv, json, bitwarden)")

    src = Path(input_file)
    accounts = parse_accounts_file(src)
    if not accounts:
        raise ValueError(f"No valid accounts found in {src}")

    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    if fmt_clean == "json":
        out_path = target_dir / "accounts.json"
        export_to_json(accounts, out_path)
    elif fmt_clean == "bitwarden":
        out_path = target_dir / "bitwarden_import.csv"
        export_to_bitwarden(accounts, out_path)
    else:
        out_path = target_dir / "accounts.csv"
        export_to_csv(accounts, out_path)

    return out_path
