"""Validation and normalization helpers for Iranian SMS primitives."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from ..conf import app_settings

_DIGIT_TRANSLATION = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_IRAN_MOBILE_RE = re.compile(r"^09\d{9}$")
_OTP_CODE_RE = re.compile(r"^\d{4,6}$")


def normalize_digits(value: str) -> str:
    """Convert Persian and Arabic-Indic digits to ASCII digits."""
    return str(value or "").translate(_DIGIT_TRANSLATION)


def normalize_iran_mobile(value: str) -> str:
    """Normalize Iranian mobile numbers into canonical 11-digit ``09xxxxxxxxx`` form."""
    mobile = re.sub(r"[\s().-]+", "", normalize_digits(str(value or "").strip()))
    if mobile.startswith("+98"):
        mobile = f"0{mobile[3:]}"
    elif mobile.startswith("0098"):
        mobile = f"0{mobile[4:]}"
    elif mobile.startswith("98") and len(mobile) == 12:
        mobile = f"0{mobile[2:]}"
    elif mobile.startswith("9") and len(mobile) == 10:
        mobile = f"0{mobile}"
    return mobile


def validate_iran_mobile(value: str) -> str:
    """Validate and return canonical Iranian mobile number ``09xxxxxxxxx``."""
    mobile = normalize_iran_mobile(value)
    if not _IRAN_MOBILE_RE.fullmatch(mobile):
        raise ValueError("شماره موبایل گیرنده معتبر نیست (فرمت صحیح: 09123456789).")
    return mobile


def validate_base_url(value: str) -> str:
    """Validate a provider base URL configured in Admin."""
    cleaned = str(value or "").strip().rstrip("/")
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    allowed_schemes = {"https", "http"} if app_settings.ALLOW_INSECURE_HTTP_URLS else {"https"}
    if parsed.scheme not in allowed_schemes or not parsed.netloc:
        if parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"}:
            return cleaned
        raise ValueError("نشانی پایه سرویس باید با https:// آغاز شود و دامنه معتبر داشته باشد.")
    return cleaned


def validate_endpoint_or_url(value: str) -> str:
    """Validate a relative endpoint path (e.g. ``/api/v1/sms/send``) or full HTTPS URL."""
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    if "://" in cleaned:
        return validate_base_url(cleaned)
    if not cleaned.startswith("/"):
        cleaned = f"/{cleaned}"
    return cleaned


def validate_otp_code(value: Any) -> str:
    """Validate and return a 4-to-6-digit OTP code string."""
    code = normalize_digits(str(value or "").strip())
    if not _OTP_CODE_RE.fullmatch(code):
        raise ValueError("کد تایید (OTP) باید یک رشته ۴ تا ۶ رقمی باشد.")
    return code


def validate_iso8601_with_timezone(value: datetime | str, *, field_name: str = "timestamp") -> str:
    """Validate a timezone-aware datetime or ISO 8601 string and return its ISO 8601 form."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw or ("T" not in raw and " " not in raw):
            raise ValueError(f"فیلد «{field_name}» باید یک تاریخ و زمان معتبر ISO 8601 با منطقه زمانی باشد.")
        normalized = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
        try:
            dt = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError(f"فیلد «{field_name}» قالب ISO 8601 معتبر ندارد.") from exc
    else:
        raise ValueError(f"فیلد «{field_name}» باید تاریخ و زمان ISO 8601 باشد.")

    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"فیلد «{field_name}» باید دارای منطقه زمانی (timezone) باشد.")
    return dt.isoformat()
