#!/usr/bin/env python3
"""Upload 3D IV surface / mispricing payloads to Skew-3D-Implied-Volatility KV."""

from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import certifi
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SCRIPTS))

from cf_utils import verify_token  # noqa: E402

DEFAULT_NAMESPACE_NAME = "Skew-3D-Implied-Volatility"
DEFAULT_NAMESPACE_ID = "6090feecea284af3a313401f8d0ef0a9"
DEFAULT_PAYLOAD = ROOT / "data" / "iv_surface_payload.json"
_SSL_CTX = ssl.create_default_context(cafile=certifi.where())
DEFAULT_CREDENTIALS = Path("/Users/ruslantkach/Desktop/economic-calendar/.cloudflare-credentials.json")


def clean_token(raw: str) -> str:
    match = re.search(r"cfat_[A-Za-z0-9_\-]+", raw or "")
    if match:
        return match.group(0)
    return (raw or "").strip()


def load_credentials(account_id: str, api_token: str, credentials_path: Path | None) -> tuple[str, str]:
    load_dotenv(ROOT / ".env")
    if account_id and api_token:
        return account_id.strip().lower(), clean_token(api_token)
    cred_path = credentials_path or DEFAULT_CREDENTIALS
    if cred_path.exists():
        data = json.loads(cred_path.read_text(encoding="utf-8"))
        return (
            str(data.get("account_id", account_id)).strip().lower(),
            clean_token(str(data.get("api_token", api_token))),
        )
    return (
        (os.getenv("CLOUDFLARE_ACCOUNT_ID", account_id) or "").strip().lower(),
        clean_token(os.getenv("CLOUDFLARE_API_TOKEN", api_token) or ""),
    )


def compact_json(obj: object) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def kv_get_json(account_id: str, namespace_id: str, api_token: str, key: str):
    encoded = urllib.parse.quote(key, safe="")
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}"
        f"/storage/kv/namespaces/{namespace_id}/values/{encoded}"
    )
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_token}"})
    try:
        with urllib.request.urlopen(req, timeout=120, context=_SSL_CTX) as resp:
            raw = resp.read().decode()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    return json.loads(raw) if raw else None


def list_summary_dates(account_id: str, namespace_id: str, api_token: str) -> list[str]:
    """Discover historical as_of dates from existing summary keys (never overwrite)."""
    dates: set[str] = set()
    cursor = None
    while True:
        qs = ["limit=1000", "prefix=as_of/"]
        if cursor:
            qs.append(f"cursor={urllib.parse.quote(cursor)}")
        url = (
            f"https://api.cloudflare.com/client/v4/accounts/{account_id}"
            f"/storage/kv/namespaces/{namespace_id}/keys?{'&'.join(qs)}"
        )
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_token}"})
        with urllib.request.urlopen(req, timeout=120, context=_SSL_CTX) as resp:
            data = json.loads(resp.read().decode())
        for item in data.get("result") or []:
            name = item.get("name") or ""
            match = re.match(r"as_of/(\d{4}-\d{2}-\d{2})/summary$", name)
            if match:
                dates.add(match.group(1))
        cursor = (data.get("result_info") or {}).get("cursor")
        if not cursor:
            break
    return sorted(dates)


def upload_one(
    *,
    account_id: str,
    namespace_id: str,
    api_token: str,
    key: str,
    value: str,
    max_retries: int = 6,
) -> None:
    """Write a single KV value (reliable fallback when bulk is flaky)."""
    encoded = urllib.parse.quote(key, safe="")
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}"
        f"/storage/kv/namespaces/{namespace_id}/values/{encoded}"
    )
    raw = value.encode("utf-8")
    for attempt in range(max_retries):
        req = urllib.request.Request(
            url,
            data=raw,
            method="PUT",
            headers={
                "Authorization": f"Bearer {api_token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120, context=_SSL_CTX) as resp:
                result = json.loads(resp.read().decode())
                if not result.get("success"):
                    raise RuntimeError(f"KV put failed for {key}: {result}")
                return
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 524) and attempt + 1 < max_retries:
                time.sleep(min(2**attempt, 30))
                continue
            raise
        except (TimeoutError, urllib.error.URLError, ssl.SSLError, OSError):
            if attempt + 1 < max_retries:
                time.sleep(min(2**attempt, 30))
                continue
            raise


def upload_bulk(
    *,
    account_id: str,
    namespace_id: str,
    api_token: str,
    entries: list[dict[str, str]],
    max_retries: int = 6,
) -> None:
    if not entries:
        return
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}"
        f"/storage/kv/namespaces/{namespace_id}/bulk"
    )
    body = json.dumps(entries).encode("utf-8")
    bulk_ok = False
    for attempt in range(max_retries):
        req = urllib.request.Request(
            url,
            data=body,
            method="PUT",
            headers={
                "Authorization": f"Bearer {api_token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=300, context=_SSL_CTX) as resp:
                result = json.loads(resp.read().decode())
                if not result.get("success"):
                    raise RuntimeError(f"KV bulk upload failed: {result}")
                bulk_ok = True
                break
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 524) and attempt + 1 < max_retries:
                time.sleep(min(2**attempt, 30))
                continue
            raise
        except (TimeoutError, urllib.error.URLError, ssl.SSLError, OSError):
            if attempt + 1 < max_retries:
                time.sleep(min(2**attempt, 30))
                continue
            raise

    # Bulk can report success while values remain unreadable or stale; verify + repair.
    # For manifest, require latest_date/date_count to match — existence alone is not enough.
    missing: list[dict[str, str]] = []
    for entry in entries:
        got = kv_get_json(account_id, namespace_id, api_token, entry["key"])
        if got is None:
            missing.append(entry)
            continue
        if entry["key"] == "manifest":
            expected = json.loads(entry["value"])
            if got.get("latest_date") != expected.get("latest_date") or got.get(
                "date_count"
            ) != expected.get("date_count"):
                missing.append(entry)
    if missing:
        print(
            f"  bulk verify miss/stale {len(missing)}/{len(entries)}; "
            f"falling back to single PUT",
            flush=True,
        )
        for entry in missing:
            upload_one(
                account_id=account_id,
                namespace_id=namespace_id,
                api_token=api_token,
                key=entry["key"],
                value=entry["value"],
            )
            check = kv_get_json(account_id, namespace_id, api_token, entry["key"])
            if check is None:
                raise RuntimeError(f"KV write verify failed for {entry['key']}")
            if entry["key"] == "manifest":
                expected = json.loads(entry["value"])
                if check.get("latest_date") != expected.get("latest_date") or check.get(
                    "date_count"
                ) != expected.get("date_count"):
                    raise RuntimeError(
                        f"KV manifest content verify failed: "
                        f"got latest={check.get('latest_date')} "
                        f"count={check.get('date_count')}"
                    )
    elif not bulk_ok:
        raise RuntimeError("KV bulk upload failed without fallback")


def load_matrices(payload: dict, payload_path: Path) -> dict[str, dict]:
    """Load per-ticker matrices from payload or data/matrices/{as_of}/*.json."""
    matrices = dict(payload.get("matrices") or {})
    as_of = str(payload.get("as_of") or "")
    matrix_dir = payload_path.parent / "matrices" / as_of
    if matrix_dir.is_dir():
        for path in sorted(matrix_dir.glob("*.json")):
            try:
                matrices[path.stem.upper()] = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
    return matrices


def build_entries(
    payload: dict,
    *,
    namespace_name: str,
    namespace_id: str,
    payload_path: Path,
    include_matrices: bool = True,
    historical_dates: list[str] | None = None,
) -> list[dict[str, str]]:
    as_of = str(payload["as_of"])
    uploaded_at = datetime.now(timezone.utc).isoformat()
    surface_symbols = list(payload.get("surface_symbols") or [])
    surfaces = payload.get("surfaces") or {}
    matrices = load_matrices(payload, payload_path) if include_matrices else {}
    matrix_symbols = sorted(
        set(payload.get("matrix_symbols") or [])
        | set((payload.get("matrix_index") or {}).keys())
        | set(matrices.keys())
    )

    # Append-only history: merge prior as_of dates; never drop older skew days.
    dates = sorted({*(historical_dates or []), as_of})
    latest_date = dates[-1] if dates else as_of

    summary = {
        "namespace": namespace_name,
        "namespace_id": namespace_id,
        "as_of": as_of,
        "source_options_r2": payload.get("r2_bucket")
        or payload.get("namespace")
        or "alpaca-options-matrix-backup",
        "source_options_kv": payload.get("namespace") or "alpaca-options-matrix-backup",
        "source_backend": payload.get("source_backend") or "r2",
        "source_updated_at": payload.get("source_updated_at"),
        "exported_universe": payload.get("exported_universe"),
        "kv_tickers": payload.get("kv_tickers"),
        "eligible": payload.get("eligible"),
        "tickers_with_eligible": payload.get("tickers_with_eligible"),
        "empty_no_chain": payload.get("empty_no_chain") or [],
        "hv_enrich_failed": payload.get("hv_enrich_failed") or [],
        "filter": payload.get("filter"),
        "pricing": payload.get("pricing"),
        "surface_note": payload.get("surface_note"),
        "surface_symbols": surface_symbols,
        "matrix_symbols": matrix_symbols,
        "matrix_index": payload.get("matrix_index") or {},
        "hv_by_symbol": payload.get("hv_by_symbol") or {},
        "hv_source_by_symbol": payload.get("hv_source_by_symbol") or {},
        "updated_at": uploaded_at,
    }

    overpriced = {
        "count": len(payload.get("overpriced") or []),
        "contracts": payload.get("overpriced") or [],
        "definition": "mark > HV Black-Scholes theoretical (edge=(mark-bs)/bs)",
    }
    underpriced = {
        "count": len(payload.get("underpriced") or []),
        "contracts": payload.get("underpriced") or [],
        "definition": "mark < HV Black-Scholes theoretical (edge=(mark-bs)/bs)",
    }
    ticker_bias = {
        "overpriced_bias": payload.get("ticker_bias_over") or [],
        "underpriced_bias": payload.get("ticker_bias_under") or [],
    }

    manifest = {
        "name": namespace_name,
        "namespace_id": namespace_id,
        "openapi": "3.0.3",
        "dates": dates,
        "date_count": len(dates),
        "latest_date": latest_date,
        "surface_symbols": surface_symbols,
        "matrix_symbols": matrix_symbols,
        "source": "R2 alpaca-options-matrix-backup + HV/BS enrichment",
        "source_namespace": "alpaca-options-matrix-backup",
        "source_r2_bucket": payload.get("r2_bucket")
        or payload.get("namespace_id")
        or "alpaca-options-matrix-backup",
        "source_backend": payload.get("source_backend") or "r2",
        "history_policy": "append-only as_of/{date}/*; manifest merges prior dates",
        "updated_at": uploaded_at,
        "kv_key_format": {
            "summary": "as_of/{YYYY-MM-DD}/summary",
            "surface": "as_of/{YYYY-MM-DD}/surface/{SYMBOL}",
            "matrix": "as_of/{YYYY-MM-DD}/matrix/{SYMBOL}",
            "overpriced": "as_of/{YYYY-MM-DD}/overpriced",
            "underpriced": "as_of/{YYYY-MM-DD}/underpriced",
            "ticker_bias": "as_of/{YYYY-MM-DD}/ticker-bias",
            "hv_by_symbol": "as_of/{YYYY-MM-DD}/hv-by-symbol",
        },
    }

    hv_payload = {
        "as_of": as_of,
        "count": len(payload.get("hv_by_symbol") or {}),
        "hv_by_symbol": payload.get("hv_by_symbol") or {},
        "hv_source_by_symbol": payload.get("hv_source_by_symbol") or {},
        "definition": "annualized close-to-close HV used for live BSM enrichment",
    }

    entries: list[dict[str, str]] = [
        {"key": "manifest", "value": compact_json(manifest)},
        {"key": f"as_of/{as_of}/summary", "value": compact_json(summary)},
        {"key": f"as_of/{as_of}/overpriced", "value": compact_json(overpriced)},
        {"key": f"as_of/{as_of}/underpriced", "value": compact_json(underpriced)},
        {"key": f"as_of/{as_of}/ticker-bias", "value": compact_json(ticker_bias)},
        {"key": f"as_of/{as_of}/hv-by-symbol", "value": compact_json(hv_payload)},
    ]

    for symbol in surface_symbols:
        points = surfaces.get(symbol) or []
        surface_payload = {
            "as_of": as_of,
            "symbol": symbol,
            "point_count": len(points),
            "points": points,
            "axes": {
                "x": "dte_days",
                "y": "moneyness_k_over_s",
                "z": "market_iv_percent",
            },
        }
        entries.append(
            {
                "key": f"as_of/{as_of}/surface/{symbol}",
                "value": compact_json(surface_payload),
            }
        )

    for symbol, matrix in matrices.items():
        entries.append(
            {
                "key": f"as_of/{as_of}/matrix/{symbol.upper()}",
                "value": compact_json(matrix),
            }
        )
    return entries


def main() -> None:
    load_dotenv(ROOT / ".env")
    p = argparse.ArgumentParser(description="Upload Skew 3D IV surface data to KV.")
    p.add_argument("--payload", default=str(DEFAULT_PAYLOAD))
    p.add_argument("--namespace-id", default=os.getenv("CLOUDFLARE_SKEW_IV_NAMESPACE_ID", DEFAULT_NAMESPACE_ID))
    p.add_argument("--namespace-name", default=DEFAULT_NAMESPACE_NAME)
    p.add_argument("--account-id", default=os.getenv("CLOUDFLARE_ACCOUNT_ID", ""))
    p.add_argument("--api-token", default=os.getenv("CLOUDFLARE_API_TOKEN", ""))
    p.add_argument("--credentials", default="")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--batch-size", type=int, default=25)
    p.add_argument(
        "--skip-matrices",
        action="store_true",
        help="Upload rankings/surfaces only (live matrix API reads ALPACA_MATRIX)",
    )
    args = p.parse_args()

    account_id, api_token = load_credentials(
        args.account_id,
        args.api_token,
        Path(args.credentials).expanduser() if args.credentials else None,
    )
    if not account_id or not api_token:
        raise SystemExit("Missing Cloudflare credentials")
    print(verify_token(api_token, account_id), file=sys.stderr)

    payload_path = Path(args.payload).expanduser()
    payload = json.loads(payload_path.read_text(encoding="utf-8"))

    # Preserve historical 3D skew dates: merge existing summaries + manifest.
    existing_manifest = kv_get_json(
        account_id, args.namespace_id, api_token, "manifest"
    ) or {}
    historical = set(existing_manifest.get("dates") or [])
    discovered = list_summary_dates(account_id, args.namespace_id, api_token)
    historical.update(discovered)
    historical_dates = sorted(historical)
    print(
        f"Historical as_of dates retained: {len(historical_dates)} "
        f"(latest prior={historical_dates[-1] if historical_dates else None})",
        flush=True,
    )

    entries = build_entries(
        payload,
        namespace_name=args.namespace_name,
        namespace_id=args.namespace_id,
        payload_path=payload_path,
        include_matrices=not args.skip_matrices,
        historical_dates=historical_dates,
    )
    matrix_count = sum(1 for e in entries if "/matrix/" in e["key"])
    manifest_entry = next(e for e in entries if e["key"] == "manifest")
    merged_dates = json.loads(manifest_entry["value"]).get("dates") or []
    print(
        f"Prepared {len(entries)} keys for as_of={payload.get('as_of')} "
        f"surfaces={len(payload.get('surface_symbols') or [])} matrices={matrix_count} "
        f"manifest_dates={len(merged_dates)}",
        flush=True,
    )
    if args.dry_run:
        for e in entries:
            print(f"  {e['key']} bytes={len(e['value'].encode())}")
        return

    # Write non-manifest keys first, then manifest alone last so history merge
    # cannot be clobbered by a partial/large multi-key bulk response.
    manifest_entries = [e for e in entries if e["key"] == "manifest"]
    data_entries = [e for e in entries if e["key"] != "manifest"]
    batch = max(1, args.batch_size)
    for i in range(0, len(data_entries), batch):
        chunk = data_entries[i : i + batch]
        upload_bulk(
            account_id=account_id,
            namespace_id=args.namespace_id,
            api_token=api_token,
            entries=chunk,
        )
        print(f"Uploaded batch {i // batch + 1} ({len(chunk)} keys)", flush=True)
    if manifest_entries:
        upload_bulk(
            account_id=account_id,
            namespace_id=args.namespace_id,
            api_token=api_token,
            entries=manifest_entries,
        )
        print(
            f"Uploaded merged manifest "
            f"(dates={json.loads(manifest_entries[0]['value']).get('date_count')})",
            flush=True,
        )

    summary = {
        "namespace": args.namespace_name,
        "namespace_id": args.namespace_id,
        "as_of": payload.get("as_of"),
        "keys": len(entries),
        "surface_symbols": payload.get("surface_symbols"),
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }
    out = payload_path.parent / f"skew_kv_upload_{payload.get('as_of')}.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"Done -> {args.namespace_name}", flush=True)


if __name__ == "__main__":
    main()
