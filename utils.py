import bcrypt
import secrets


PLAN_INFO = {
    "monthly":   {"label": "شهري",     "amount": 10,  "days": 30},
    "quarterly": {"label": "3 أشهر",   "amount": 30,  "days": 90},
    "yearly":    {"label": "سنوي",     "amount": 100, "days": 365},
}


def plan_label(plan: str) -> str:
    return PLAN_INFO.get(plan, {}).get("label", plan)


def amount_from_plan(plan: str) -> int:
    return PLAN_INFO.get(plan, {}).get("amount", 0)


def duration_from_plan(plan: str) -> int:
    return PLAN_INFO.get(plan, {}).get("days", 30)


def generate_activation_code() -> str:
    """كود بالشكل: SUB-A3F9-B2C7-D4E1"""
    parts = [secrets.token_hex(2).upper() for _ in range(3)]
    return "SUB-" + "-".join(parts)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(
            password.encode("utf-8"),
            password_hash.encode("utf-8"),
        )
    except Exception:
        return False


def format_dt(value) -> str:
    if not value:
        return "—"
    try:
        from datetime import datetime, timezone
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo("Asia/Damascus")
        except Exception:
            from datetime import timedelta
            tz = timezone(timedelta(hours=3))

        if isinstance(value, str):
            s = value.replace("Z", "+00:00")
            value = datetime.fromisoformat(s)

        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)

        value = value.astimezone(tz)
        return value.strftime("%Y-%m-%d  %H:%M")
    except Exception:
        return str(value)
        
def duration_hours_from_plan(plan: str) -> int:
    """يرجع المدة الافتراضية بالساعات."""
    days = PLAN_INFO.get(plan, {}).get("days", 30)
    return days * 24