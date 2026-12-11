from datetime import datetime, timedelta, timezone
import json
import secrets
import urllib.error
import urllib.request

from supabase import create_client, Client
from config import settings

if not settings.SUPABASE_URL or not settings.SUPABASE_SERVICE_ROLE_KEY:
    raise RuntimeError(
        "SUPABASE_URL أو SUPABASE_SERVICE_ROLE_KEY غير موجودين في .env"
    )

supabase: Client = create_client(
    settings.SUPABASE_URL,
    settings.SUPABASE_SERVICE_ROLE_KEY,
)


# ==========================================================
#  الاشتراكات
# ==========================================================
def get_subscription(sub_id: str):
    resp = (
        supabase.table("subscriptions")
        .select("*")
        .eq("id", sub_id)
        .execute()
    )
    if not resp.data:
        return None
    return resp.data[0]


def list_subscriptions(status: str | None = None,
                       search: str | None = None):
    q = supabase.table("subscriptions").select("*")
    if status:
        q = q.eq("status", status)
    if search:
        q = q.or_(
            f"full_name.ilike.%{search}%,"
            f"email.ilike.%{search}%,"
            f"phone.ilike.%{search}%"
        )
    resp = q.order("created_at", desc=True).limit(500).execute()
    return resp.data or []


def update_subscription(sub_id: str, data: dict):
    resp = (
        supabase.table("subscriptions")
        .update(data)
        .eq("id", sub_id)
        .execute()
    )
    return resp.data[0] if resp.data else None


def _insert_row(table_name: str, payload: dict):
    """إدراجصف مع استرجاعه — متوافق مع كل إصدارات supabase-py.

    لا نستخدم `.insert(...).select(...)` لأن سلسلة select بعد insert
    غير مدعومة في الإصدارات الأقدم من مكتبة supabase.
    """
    resp = supabase.table(table_name).insert(payload).execute()
    data = getattr(resp, "data", None)
    if not data:
        return None
    return data[0] if isinstance(data, list) else data


def get_stats():
    """إحصائيات الطلبات (بدون المحوّلة لملف العميل)."""
    resp = supabase.table("subscriptions").select("status").execute()
    rows = resp.data or []
    stats = {
        "pending": 0, "approved": 0, "active": 0,
        "rejected": 0, "expired": 0, "terminated": 0,
        "total": len(rows),
    }
    for r in rows:
        s = r.get("status") or "pending"
        if s in stats:
            stats[s] += 1
    return stats


def refresh_expired_subscriptions():
    try:
        resp = supabase.rpc("refresh_expired_subscriptions").execute()
        count = resp.data if resp.data is not None else 0
        return True, count
    except Exception as e:
        return False, str(e)


# ==========================================================
#  👥 المستخدمون (Sessions)
# ==========================================================
def list_users(search: str | None = None):
    q = supabase.table("user_sessions").select("*")
    if search:
        q = q.or_(
            f"full_name.ilike.%{search}%,"
            f"email.ilike.%{search}%,"
            f"ip_address.ilike.%{search}%,"
            f"hostname.ilike.%{search}%,"
            f"city.ilike.%{search}%,"
            f"country.ilike.%{search}%"
        )
    resp = q.order("last_seen_at", desc=True).limit(500).execute()
    return resp.data or []


def get_user(machine_id: str):
    resp = (
        supabase.table("user_sessions")
        .select("*")
        .eq("machine_id", machine_id)
        .execute()
    )
    if not resp.data:
        return None
    return resp.data[0]


def get_users_stats():
    try:
        resp = supabase.table("user_sessions").select(
            "last_seen_at"
        ).execute()
        rows = resp.data or []
    except Exception:
        return {"total": 0, "online": 0, "offline": 0}

    now = datetime.now(timezone.utc)
    online = 0
    offline = 0
    for r in rows:
        ls = r.get("last_seen_at")
        if not ls:
            offline += 1
            continue
        try:
            dt = datetime.fromisoformat(str(ls).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            diff = (now - dt).total_seconds()
            if diff < 90 * 60:
                online += 1
            else:
                offline += 1
        except Exception:
            offline += 1
    return {"total": len(rows), "online": online, "offline": offline}


# ==========================================================
#  🆘 الإشعارات للتطبيق
# ==========================================================
def send_user_notification(
    machine_id: str,
    title: str,
    body: str,
    kind: str = "info",
    created_by: str = "admin",
):
    return _insert_row("app_notifications", {
        "machine_id": machine_id,
        "title": title,
        "body": body,
        "kind": kind,
        "created_by": created_by,
    })


def list_user_notifications(machine_id: str, limit: int = 100):
    resp = (
        supabase.table("app_notifications")
        .select("*")
        .eq("machine_id", machine_id)
        .order("id", desc=True)
        .limit(limit)
        .execute()
    )
    return resp.data or []


# ==========================================================
#  💾 النسخ الاحتياطية
# ==========================================================
def list_backups(machine_id: str):
    resp = (
        supabase.table("app_backups")
        .select("*")
        .eq("machine_id", machine_id)
        .order("created_at", desc=True)
        .execute()
    )
    return resp.data or []


def get_backup_signed_url(file_path: str):
    try:
        resp = supabase.storage.from_("backups").create_signed_url(
            file_path, 3600
        )
        if resp and isinstance(resp, dict):
            return resp.get("signedURL") or resp.get("signedUrl")
    except Exception:
        pass
    return None


# ==========================================================
#  🔄 طلب تحديث الموقع
# ==========================================================
def request_user_refresh(machine_id: str) -> bool:
    try:
        supabase.table("user_sessions").update({
            "refresh_requested": True,
        }).eq("machine_id", machine_id).execute()
        return True
    except Exception:
        return False


# ==========================================================
#  💳 اشتراك المستخدم + التجديد + الإنهاء
# ==========================================================
def get_user_subscription(machine_id: str):
    resp = (
        supabase.table("subscriptions")
        .select("*")
        .eq("machine_id", machine_id)
        .order("created_at", desc=True)
        .limit(1)
        .execute()
    )
    return resp.data[0] if resp.data else None


def renew_user_subscription(
    machine_id: str,
    extra_days: int = 0,
    extra_hours: int = 0,
    admin: str = "admin",
):
    total_hours = (int(extra_days or 0) * 24) + int(extra_hours or 0)
    if total_hours <= 0:
        return False, {"message": "المدة مطلوبة"}
    try:
        resp = supabase.rpc(
            "renew_user_subscription",
            {
                "p_machine_id": machine_id,
                "p_extra_hours": total_hours,
                "p_admin": admin,
            },
        ).execute()
        if resp.data and len(resp.data) > 0:
            row = resp.data[0]
            return bool(row.get("ok")), row
        return False, {"message": "لا توجد نتيجة"}
    except Exception as e:
        return False, {"message": str(e)}


def terminate_user_subscription(
    machine_id: str,
    reason: str,
    admin: str = "admin",
):
    """إنهاء اشتراك — يفصل عند أول اتصال."""
    if not reason or not reason.strip():
        return False, {"message": "السبب مطلوب"}
    try:
        resp = supabase.rpc(
            "terminate_user_subscription",
            {
                "p_machine_id": machine_id,
                "p_reason": reason.strip(),
                "p_admin": admin,
            },
        ).execute()
        if resp.data and len(resp.data) > 0:
            row = resp.data[0]
            return bool(row.get("ok")), row
        return False, {"message": "لا توجد نتيجة"}
    except Exception as e:
        return False, {"message": str(e)}


def reactivate_user_subscription(machine_id: str):
    """إلغاء الإنهاء — يُعيد الوصول."""
    try:
        resp = supabase.rpc(
            "reactivate_user_subscription",
            {"p_machine_id": machine_id},
        ).execute()
        if resp.data and len(resp.data) > 0:
            row = resp.data[0]
            return bool(row.get("ok")), row
        return False, {"message": "لا توجد نتيجة"}
    except Exception as e:
        return False, {"message": str(e)}


# ==========================================================
#  🎫 الدعم الفني
# ==========================================================
def list_support_tickets(status: str | None = None,
                         search: str | None = None):
    q = supabase.table("support_tickets").select("*")
    if status:
        q = q.eq("status", status)
    if search:
        q = q.or_(
            f"user_name.ilike.%{search}%,"
            f"user_email.ilike.%{search}%,"
            f"user_phone.ilike.%{search}%,"
            f"machine_id.ilike.%{search}%"
        )
    resp = q.order("updated_at", desc=True).limit(500).execute()
    return resp.data or []


def get_support_ticket(ticket_id: str):
    resp = (
        supabase.table("support_tickets")
        .select("*")
        .eq("id", ticket_id)
        .execute()
    )
    if not resp.data:
        return None
    return resp.data[0]


def get_support_messages(ticket_id: str, since_id: int = 0,
                          limit: int = 300):
    q = (
        supabase.table("support_messages")
        .select("*")
        .eq("ticket_id", ticket_id)
        .order("id")
        .limit(limit)
    )
    if since_id and since_id > 0:
        q = q.gt("id", since_id)
    resp = q.execute()
    return resp.data or []


def get_support_stats():
    try:
        resp = supabase.rpc("support_stats").execute()
        if resp.data and len(resp.data) > 0:
            return resp.data[0]
    except Exception:
        pass
    resp = supabase.table("support_tickets").select(
        "status,has_new_user_msg"
    ).execute()
    rows = resp.data or []
    stats = {
        "total": len(rows), "open_count": 0, "waiting_count": 0,
        "resolved_count": 0, "closed_count": 0, "unread_count": 0,
    }
    for r in rows:
        s = r.get("status") or "open"
        if s == "open":
            stats["open_count"] += 1
        elif s == "waiting_user":
            stats["waiting_count"] += 1
        elif s == "resolved":
            stats["resolved_count"] += 1
        elif s == "closed":
            stats["closed_count"] += 1
        if r.get("has_new_user_msg"):
            stats["unread_count"] += 1
    return stats


def admin_send_support_message(ticket_id: str, body: str,
                                kind: str = "text",
                                metadata: dict | None = None):
    text = (body or "").strip()
    if not text:
        return None

    # ✅ منع التكرار: نفس رسالة الأدمن خلال 10 ثوانٍ تُعتبر إرسالاً واحداً
    try:
        recent = (
            supabase.table("support_messages")
            .select("id, body, created_at")
            .eq("ticket_id", ticket_id)
            .eq("sender", "admin")
            .order("id", desc=True)
            .limit(3)
            .execute()
            .data or []
        )
        now = datetime.now(timezone.utc)
        for r in recent:
            if (r.get("body") or "") != text[:4000]:
                continue
            try:
                at = datetime.fromisoformat(
                    str(r.get("created_at") or "").replace("Z", "+00:00")
                )
                if at.tzinfo is None:
                    at = at.replace(tzinfo=timezone.utc)
                if (now - at).total_seconds() < 10:
                    return r.get("id")
            except Exception:
                continue
    except Exception:
        pass

    payload = {
        "ticket_id": ticket_id,
        "sender": "admin",
        "body": text[:4000],
        "kind": kind,
    }
    if metadata:
        payload["metadata"] = metadata
    inserted = _insert_row("support_messages", payload)
    supabase.table("support_tickets").update({
        "has_new_admin_msg": True,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "status": "waiting_user",
    }).eq("id", ticket_id).execute()
    return (inserted or {}).get("id") if isinstance(inserted, dict) else True


def close_support_ticket(ticket_id: str, resolved: bool = True):
    new_status = "resolved" if resolved else "closed"
    supabase.table("support_tickets").update({
        "status": new_status,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "has_new_user_msg": False,
        "has_new_admin_msg": False,
    }).eq("id", ticket_id).execute()


def reopen_support_ticket(ticket_id: str):
    supabase.table("support_tickets").update({
        "status": "open",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", ticket_id).execute()


def mark_support_read_by_admin(ticket_id: str):
    try:
        supabase.rpc(
            "mark_support_read_by_admin",
            {"p_ticket_id": ticket_id},
        ).execute()
    except Exception:
        pass


# ==========================================================
#  🎟️ أكواد السماح
# ==========================================================
def generate_allow_code() -> str:
    parts = [secrets.token_hex(2).upper() for _ in range(3)]
    return "ALLOW-" + "-".join(parts)


def create_allow_code(ticket_id: str, duration_hours: int,
                       custom_note: str = ""):
    ticket = get_support_ticket(ticket_id)
    if not ticket:
        return None
    machine_id = ticket.get("machine_id")
    reason = ticket.get("reason")
    if not machine_id:
        return None
    duration_hours = max(1, min(int(duration_hours or 0), 87600))
    if duration_hours <= 0:
        return None
    code = generate_allow_code()
    expires_at = (
        datetime.now(timezone.utc) + timedelta(hours=duration_hours)
    )
    try:
        _insert_row("allow_codes", {
            "code": code,
            "machine_id": machine_id,
            "reason": reason,
            "duration_hours": duration_hours,
            "expires_at": expires_at.isoformat(),
            "ticket_id": ticket_id,
        })
    except Exception:
        return None

    days = duration_hours // 24
    hours = duration_hours % 24
    if days > 0 and hours > 0:
        duration_text = f"{days} يوم و {hours} ساعة"
    elif days > 0:
        duration_text = f"{days} يوم"
    else:
        duration_text = f"{hours} ساعة"
    msg_body = (
        f"🔐 كود السماح: {code}\n\n"
        f"⏱️ المدة: {duration_text}\n"
        f"⚠️ صالح لمرة واحدة على هذا الجهاز فقط.\n\n"
        f"انسخ الكود والصقه في خانة «كود السماح» بالأسفل."
    )
    if custom_note:
        msg_body += f"\n\n📝 {custom_note}"
    admin_send_support_message(
        ticket_id, msg_body, kind="allow_code",
        metadata={"code": code, "duration_hours": duration_hours},
    )
    return {
        "code": code,
        "duration_hours": duration_hours,
        "expires_at": expires_at.isoformat(),
        "duration_text": duration_text,
    }


# ==========================================================
#  🆕 2026-12-10 — الطلبات الجديدة فقط + العملاء (الحسابات)
# ==========================================================
def _fetch_all_subscriptions(limit: int = 5000):
    """كل الاشتراكات بترتيب تصاعدي (الأقدم أولاً)."""
    resp = (
        supabase.table("subscriptions")
        .select("*")
        .order("created_at", desc=False)
        .limit(limit)
        .execute()
    )
    return resp.data or []


def _customer_key(row: dict) -> str:
    """مفتاح هوية العميل: الحساب أولاً، ثم الإيميل، ثم الجهاز."""
    aid = str(row.get("account_id") or "").strip()
    if aid:
        return f"acc:{aid}"
    email = str(row.get("email") or "").strip().lower()
    if email:
        return f"mail:{email}"
    return f"mid:{row.get('machine_id') or ''}"


def _first_request_ids(rows: list) -> set:
    """معرّفات الطلبات التي تُعدّ أول طلب لصاحبها (اشتراك جديد)."""
    seen = set()
    first = set()
    for r in rows:
        key = _customer_key(r)
        if key not in seen:
            seen.add(key)
            first.add(r.get("id"))
    return first


def list_new_requests(status: str | None = None, search: str | None = None):
    """الطلبات الجديدة فقط — طلبات التجديد لا تظهر هنا."""
    all_rows = _fetch_all_subscriptions()
    first_ids = _first_request_ids(all_rows)

    rows = [r for r in all_rows if r.get("id") in first_ids]
    rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)

    if status:
        rows = [r for r in rows if r.get("status") == status]

    if search:
        s = search.strip().lower()
        rows = [
            r for r in rows
            if s in str(r.get("full_name") or "").lower()
            or s in str(r.get("email") or "").lower()
            or s in str(r.get("phone") or "").lower()
        ]
    return rows


def get_new_requests_stats():
    """إحصائيات الطلبات الجديدة فقط."""
    all_rows = _fetch_all_subscriptions()
    first_ids = _first_request_ids(all_rows)
    rows = [r for r in all_rows if r.get("id") in first_ids]

    stats = {
        "pending": 0, "approved": 0, "active": 0,
        "rejected": 0, "expired": 0, "terminated": 0,
        "total": len(rows),
    }
    for r in rows:
        s = r.get("status") or "pending"
        if s in stats:
            stats[s] += 1
    return stats


def _merge_customer(acc: dict | None, last: dict | None, sess: dict | None):
    """يبني سجل عميل موحّد من (حساب + آخر اشتراك + جلسة الجهاز)."""
    full_name = ""
    if acc:
        full_name = " ".join(
            p for p in (
                acc.get("first_name"),
                acc.get("father_name"),
                acc.get("last_name"),
            ) if p
        ).strip()
    if not full_name and last:
        full_name = str(last.get("full_name") or "").strip()

    machine_id = None
    if last and last.get("machine_id"):
        machine_id = last.get("machine_id")
    elif sess and sess.get("machine_id"):
        machine_id = sess.get("machine_id")

    return {
        "account_id": acc.get("id") if acc else None,
        "auth_user_id": acc.get("auth_user_id") if acc else None,
        "has_account": bool(acc),
        "machine_id": machine_id,
        "full_name": full_name or "—",
        "email": (acc.get("email") if acc else None)
                 or (last.get("email") if last else None) or "",
        "phone": (acc.get("phone") if acc else None)
                 or (last.get("phone") if last else None) or "",
        "country_code": acc.get("country_code") if acc else None,
        "created_at": (acc.get("created_at") if acc else None)
                      or (last.get("created_at") if last else None),
        # بيانات الجهاز والشبكة
        "ip_address": sess.get("ip_address") if sess else None,
        "city": sess.get("city") if sess else None,
        "country": sess.get("country") if sess else None,
        "isp": sess.get("isp") if sess else None,
        "hostname": sess.get("hostname") if sess else None,
        "os_info": sess.get("os_info") if sess else None,
        "app_version": sess.get("app_version") if sess else None,
        "last_seen_at": sess.get("last_seen_at") if sess else None,
        # آخر اشتراك
        "sub_id": last.get("id") if last else None,
        "sub_status": last.get("status") if last else None,
        "sub_plan": last.get("plan") if last else None,
        "sub_expires_at": last.get("expires_at") if last else None,
        "sub_activated_at": last.get("activated_at") if last else None,
        "sub_duration_hours": last.get("duration_hours") if last else None,
        "sub_activation_code": last.get("activation_code") if last else None,
        "sub_termination_reason": last.get("termination_reason") if last else None,
    }


def list_customers(search: str | None = None):
    """كل العملاء: أصحاب الحسابات + المشتركون القدامى بلا حساب."""
    try:
        accounts = (
            supabase.table("accounts")
            .select("*")
            .order("created_at", desc=True)
            .limit(2000)
            .execute()
            .data or []
        )
    except Exception:
        accounts = []

    subs = _fetch_all_subscriptions()

    try:
        sessions = (
            supabase.table("user_sessions")
            .select("*")
            .limit(2000)
            .execute()
            .data or []
        )
    except Exception:
        sessions = []

    sess_by_mid = {s.get("machine_id"): s for s in sessions if s.get("machine_id")}

    last_by_account: dict = {}
    last_legacy: dict = {}
    for r in subs:  # تصاعدي ⇒ آخر قيمة هي الأحدث
        aid = r.get("account_id")
        if aid:
            last_by_account[aid] = r
        else:
            last_legacy[_customer_key(r)] = r

    out = []
    for acc in accounts:
        last = last_by_account.get(acc.get("id"))
        mid = last.get("machine_id") if last else None
        out.append(_merge_customer(acc, last, sess_by_mid.get(mid)))

    for _, last in last_legacy.items():
        out.append(_merge_customer(None, last, sess_by_mid.get(last.get("machine_id"))))

    if search:
        s = search.strip().lower()
        out = [
            c for c in out
            if s in str(c.get("full_name") or "").lower()
            or s in str(c.get("email") or "").lower()
            or s in str(c.get("phone") or "").lower()
            or s in str(c.get("ip_address") or "").lower()
            or s in str(c.get("hostname") or "").lower()
            or s in str(c.get("city") or "").lower()
            or s in str(c.get("country") or "").lower()
        ]

    out.sort(
        key=lambda c: str(c.get("last_seen_at") or c.get("created_at") or ""),
        reverse=True,
    )
    return out


def get_customers_stats():
    rows = list_customers()
    now = datetime.now(timezone.utc)
    online = offline = 0
    for c in rows:
        ls = c.get("last_seen_at")
        if not ls:
            offline += 1
            continue
        try:
            dt = datetime.fromisoformat(str(ls).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if (now - dt).total_seconds() < 90 * 60:
                online += 1
            else:
                offline += 1
        except Exception:
            offline += 1
    return {"total": len(rows), "online": online, "offline": offline}


def get_customer_by_machine(machine_id: str):
    """سجل العميل الموحّد انطلاقاً من معرّف الجهاز."""
    if not machine_id:
        return None

    try:
        subs = (
            supabase.table("subscriptions")
            .select("*")
            .eq("machine_id", machine_id)
            .order("created_at", desc=True)
            .limit(1)
            .execute()
            .data or []
        )
    except Exception:
        subs = []
    last = subs[0] if subs else None

    try:
        sess_rows = (
            supabase.table("user_sessions")
            .select("*")
            .eq("machine_id", machine_id)
            .limit(1)
            .execute()
            .data or []
        )
    except Exception:
        sess_rows = []
    sess = sess_rows[0] if sess_rows else None

    acc = None
    if last and last.get("account_id"):
        try:
            acc_rows = (
                supabase.table("accounts")
                .select("*")
                .eq("id", last["account_id"])
                .limit(1)
                .execute()
                .data or []
            )
            acc = acc_rows[0] if acc_rows else None
        except Exception:
            acc = None

    if not last and not sess:
        return None

    return _merge_customer(acc, last, sess)


def list_customer_renewals(account_id: str | None = None,
                           machine_id: str | None = None):
    """طلبات التجديد الخاصة بعميل — تظهر في بروفايله لا في الرئيسية."""
    q = supabase.table("subscriptions").select("*")
    if account_id:
        q = q.eq("account_id", account_id)
    elif machine_id:
        q = q.eq("machine_id", machine_id)
    else:
        return []

    try:
        return q.order("created_at", desc=True).limit(200).execute().data or []
    except Exception:
        return []


def get_active_device(account_id: str):
    """الجهاز المحجوز حالياً — أي جلسة غير محرَّرة (بلا مهلة خمول)."""
    if not account_id:
        return None
    try:
        rows = (
            supabase.table("device_sessions")
            .select("machine_id, last_seen_at, token")
            .eq("account_id", account_id)
            .is_("released_at", None)
            .order("last_seen_at", desc=True)
            .limit(1)
            .execute()
            .data or []
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "out_machine_id": r.get("machine_id"),
            "out_last_seen_at": r.get("last_seen_at"),
            "out_token": r.get("token"),
        }
    except Exception:
        return None


def release_device(machine_id: str | None = None,
                   account_id: str | None = None,
                   reason: str = "admin"):
    """تحرير الجهاز من لوحة الإدارة."""
    token = None
    if account_id:
        dev = get_active_device(account_id)
        if dev:
            token = dev.get("out_token")

    if not token and not machine_id:
        return False, {"message": "لا يوجد جهاز محجوز"}

    try:
        resp = supabase.rpc(
            "release_device_session",
            {
                "p_token": token,
                "p_machine_id": None if token else machine_id,
                "p_reason": reason,
            },
        ).execute()
        return True, {"released": resp.data or 0}
    except Exception as e:
        return False, {"message": str(e)}


def send_password_reset_code(email: str):
    """يرسل رمز إعادة تعيين كلمة المرور عبر دالة reset-start."""
    if not email:
        return False, {"error": "لا يوجد بريد إلكتروني"}

    url = f"{settings.SUPABASE_URL.rstrip('/')}/functions/v1/reset-start"
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
    }
    req = urllib.request.Request(
        url,
        data=json.dumps({"email": email}).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            body = resp.read().decode("utf-8")
            return True, (json.loads(body) if body else {})
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8"))
        except Exception:
            err = {}
        return False, err
    except Exception as e:
        return False, {"error": str(e)}


# ==========================================================
#  🆕 تعديل بيانات العميل (بعد التحقق من الهوية)
# ==========================================================
def _auth_admin_update_user(user_id: str, payload: dict):
    """تحديث مستخدم في Supabase Auth عبر Admin API."""
    url = f"{settings.SUPABASE_URL.rstrip('/')}/auth/v1/admin/users/{user_id}"
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = resp.read().decode("utf-8")
            return True, (json.loads(body) if body else {})
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8"))
        except Exception:
            err = {}
        return False, err
    except Exception as e:
        return False, {"error": str(e)}


def _digits(value) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def email_taken(email: str, exclude_account_id: str | None = None,
                exclude_machine_id: str | None = None) -> bool:
    """هل البريد مستخدم لعميل آخر؟ (accounts + subscriptions)"""
    target = (email or "").strip().lower()
    if not target:
        return False

    try:
        accs = supabase.table("accounts").select("id, email").execute().data or []
    except Exception:
        accs = []
    for a in accs:
        if (a.get("email") or "").strip().lower() != target:
            continue
        if exclude_account_id and a.get("id") == exclude_account_id:
            continue
        return True

    try:
        subs = (
            supabase.table("subscriptions")
            .select("account_id, email, machine_id")
            .execute()
            .data or []
        )
    except Exception:
        subs = []
    for s in subs:
        if (s.get("email") or "").strip().lower() != target:
            continue
        if exclude_account_id and s.get("account_id") == exclude_account_id:
            continue
        if (not s.get("account_id")) and exclude_machine_id \
                and s.get("machine_id") == exclude_machine_id:
            continue
        return True
    return False


def phone_taken(phone: str, exclude_account_id: str | None = None,
                exclude_machine_id: str | None = None) -> bool:
    """هل الهاتف مستخدم لعميل آخر؟ (مقارنة بالأرقام فقط)"""
    key = _digits(phone)
    if len(key) < 6:
        return False

    try:
        accs = supabase.table("accounts").select("id, phone").execute().data or []
    except Exception:
        accs = []
    for a in accs:
        if _digits(a.get("phone")) != key:
            continue
        if exclude_account_id and a.get("id") == exclude_account_id:
            continue
        return True

    try:
        subs = (
            supabase.table("subscriptions")
            .select("account_id, phone, machine_id")
            .execute()
            .data or []
        )
    except Exception:
        subs = []
    for s in subs:
        if _digits(s.get("phone")) != key:
            continue
        if exclude_account_id and s.get("account_id") == exclude_account_id:
            continue
        if (not s.get("account_id")) and exclude_machine_id \
                and s.get("machine_id") == exclude_machine_id:
            continue
        return True
    return False


def change_account_email(
    account_id: str,
    auth_user_id: str | None,
    new_email: str,
    machine_id: str | None = None,
):
    """تغيير بريد العميل في Auth وفي accounts والاشتراكات والجلسات."""
    email = (new_email or "").strip().lower()
    if not email or "@" not in email:
        return False, {"error": "بريد غير صحيح"}
    if not account_id:
        return False, {"error": "لا يوجد حساب مرتبط"}

    if email_taken(
        email,
        exclude_account_id=account_id,
        exclude_machine_id=machine_id,
    ):
        return False, {
            "error": "هذا البريد مستخدم لعميل آخر — لا يمكن استخدامه"
        }

    if auth_user_id:
        ok, res = _auth_admin_update_user(
            auth_user_id, {"email": email, "email_confirm": True}
        )
        if not ok:
            return False, {
                "error": (res or {}).get("msg")
                or (res or {}).get("message")
                or "تعذّر تحديث بريد الدخول"
            }

    try:
        supabase.table("accounts").update({"email": email}).eq(
            "id", account_id
        ).execute()
    except Exception as e:
        return False, {"error": f"تعذّر تحديث الحساب: {e}"}

    try:
        supabase.table("subscriptions").update({"email": email}).eq(
            "account_id", account_id
        ).execute()
    except Exception:
        pass

    if machine_id:
        try:
            supabase.table("subscriptions").update({"email": email}).eq(
                "machine_id", machine_id
            ).execute()
            supabase.table("user_sessions").update({"email": email}).eq(
                "machine_id", machine_id
            ).execute()
        except Exception:
            pass

    return True, {"email": email}


def change_account_phone(
    account_id: str,
    phone: str,
    country_code: str | None,
    machine_id: str | None = None,
):
    """تغيير هاتف العميل في accounts والاشتراكات والجلسات."""
    clean = (phone or "").strip()
    if not clean:
        return False, {"error": "رقم الهاتف مطلوب"}
    if not account_id:
        return False, {"error": "لا يوجد حساب مرتبط"}

    if phone_taken(
        clean,
        exclude_account_id=account_id,
        exclude_machine_id=machine_id,
    ):
        return False, {
            "error": "رقم الهاتف مستخدم لعميل آخر — لا يمكن استخدامه"
        }

    try:
        supabase.table("accounts").update({
            "phone": clean,
            "country_code": (country_code or "").strip() or None,
        }).eq("id", account_id).execute()
    except Exception as e:
        return False, {"error": f"تعذّر تحديث الحساب: {e}"}

    try:
        supabase.table("subscriptions").update({"phone": clean}).eq(
            "account_id", account_id
        ).execute()
    except Exception:
        pass

    if machine_id:
        try:
            supabase.table("subscriptions").update({"phone": clean}).eq(
                "machine_id", machine_id
            ).execute()
            supabase.table("user_sessions").update({"phone": clean}).eq(
                "machine_id", machine_id
            ).execute()
        except Exception:
            pass

    return True, {"phone": clean}