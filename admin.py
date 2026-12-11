from datetime import datetime, timedelta, timezone
from urllib.parse import quote
import secrets

from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from config import settings
import supabase_client as sb
from email_sender import send_activation_email, send_verify_code_email
from whatsapp_sender import send_whatsapp_message
from utils import (
    generate_activation_code,
    verify_password,
    plan_label,
    amount_from_plan,
    duration_from_plan,
    format_dt,
)

app = FastAPI(docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=settings.SESSION_SECRET)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

templates.env.filters["dt"] = format_dt
templates.env.filters["plan_label"] = plan_label
templates.env.globals["plan_label"] = plan_label
templates.env.globals["amount_from_plan"] = amount_from_plan


def support_unread_count() -> int:
    try:
        stats = sb.get_support_stats()
        return int(stats.get("unread_count", 0) or 0)
    except Exception:
        return 0

templates.env.globals["support_unread_count"] = support_unread_count


# ==========================================================
#  مساعدات
# ==========================================================
def require_login(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=303)
    return None


def flash(request: Request, message: str, kind: str = "info"):
    request.session.setdefault("_flashes", []).append(
        {"msg": message, "kind": kind}
    )


def pop_flashes(request: Request):
    return request.session.pop("_flashes", [])


# ==========================================================
#  التحقق من هوية العميل (لدعم التغيير وإنهاء الجلسة)
# ==========================================================
VERIFY_TTL_SECONDS = 900  # 15 دقيقة


def _gen_verify_code() -> str:
    return f"{secrets.randbelow(1000000):06d}"


def _utc_now():
    return datetime.now(timezone.utc)


def _is_verified(request: Request, machine_id: str) -> bool:
    """هل تم التحقق من هوية هذا العميل خلال آخر 15 دقيقة؟"""
    v = request.session.get("verified") or {}
    if v.get("mid") != machine_id:
        return False
    try:
        at = datetime.fromisoformat(v.get("at") or "")
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return (_utc_now() - at).total_seconds() < VERIFY_TTL_SECONDS
    except Exception:
        return False


def _pending_code(request: Request, machine_id: str):
    """الرمز المُرسل حديثاً (لعرضه للموظف) إن لم تنتهِ صلاحيته."""
    v = request.session.get("verify") or {}
    if v.get("mid") != machine_id:
        return None
    try:
        at = datetime.fromisoformat(v.get("at") or "")
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if (_utc_now() - at).total_seconds() >= VERIFY_TTL_SECONDS:
            return None
    except Exception:
        return None
    return v.get("code")


# ==========================================================
#  تسجيل الدخول
# ==========================================================
@app.get("/")
async def root(request: Request):
    if request.session.get("user"):
        return RedirectResponse("/dashboard", status_code=303)
    return RedirectResponse("/login", status_code=303)


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if request.session.get("user"):
        return RedirectResponse("/dashboard", status_code=303)
    return templates.TemplateResponse(
        "login.html",
        {"request": request, "flashes": pop_flashes(request)},
    )


@app.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    if (
        username.strip() == settings.ADMIN_USERNAME
        and settings.ADMIN_PASSWORD_HASH
        and verify_password(password, settings.ADMIN_PASSWORD_HASH)
    ):
        request.session["user"] = username.strip()
        return RedirectResponse("/dashboard", status_code=303)
    flash(request, "اسم المستخدم أو كلمة المرور غير صحيحة", "error")
    return RedirectResponse("/login", status_code=303)


@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ==========================================================
#  📋 الطلبات
# ==========================================================
@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard(
    request: Request, 
    status: str = "", 
    q: str = "", 
    date_filter: str = "this_week", 
    start_date: str = "", 
    end_date: str = ""
):
    redirect = require_login(request)
    if redirect:
        return redirect

    try:
        sb.refresh_expired_subscriptions()
    except Exception:
        pass

    try:
        rows = sb.list_new_requests(status=status or None, search=q.strip() or None)
        stats = sb.get_new_requests_stats()
    except Exception as e:
        flash(request, f"خطأ في جلب البيانات: {e}", "error")
        rows = []
        stats = {}

    # ==========================================
    # ✅ منطق فلترة التواريخ للتحميل الأولي
    # ==========================================
    today = datetime.now(timezone.utc).date()
    start_d = today - timedelta(days=7) 
    end_d = today

    if date_filter == "today":
        start_d = today
    elif date_filter == "yesterday":
        start_d = today - timedelta(days=1)
        end_d = start_d
    elif date_filter == "this_week":
        start_d = today - timedelta(days=7)
    elif date_filter == "this_month":
        start_d = today.replace(day=1)
    elif date_filter == "this_year":
        start_d = today.replace(month=1, day=1)
    elif date_filter == "custom" and start_date and end_date:
        try:
            start_d = datetime.strptime(start_date, "%Y-%m-%d").date()
            end_d = datetime.strptime(end_date, "%Y-%m-%d").date()
        except Exception:
            pass

    if end_d < start_d:
        start_d, end_d = end_d, start_d
        
    delta_days = (end_d - start_d).days + 1
    if delta_days > 366:
        delta_days = 366
        start_d = end_d - timedelta(days=366)

    chart_labels = []
    chart_orders = []
    chart_users = []
    chart_support = []
    ar_days = {0: 'الاثنين', 1: 'الثلاثاء', 2: 'الأربعاء', 3: 'الخميس', 4: 'الجمعة', 5: 'السبت', 6: 'الأحد'}
    
    try:
        all_subs_chart = sb.list_subscriptions()
        all_users_chart = sb.list_users()
        all_tickets_chart = sb.list_support_tickets()
    except Exception:
        all_subs_chart, all_users_chart, all_tickets_chart = [], [], []

    for i in range(delta_days):
        current_date = start_d + timedelta(days=i)
        date_str = current_date.strftime('%Y-%m-%d')
        label = ar_days.get(current_date.weekday(), date_str) if delta_days <= 14 else current_date.strftime('%m-%d')
        chart_labels.append(label)
        
        chart_orders.append(sum(1 for r in all_subs_chart if r.get('created_at') and str(r['created_at']).startswith(date_str)))
        chart_users.append(sum(1 for r in all_users_chart if r.get('last_seen_at') and str(r['last_seen_at']).startswith(date_str)))
        chart_support.append(sum(1 for r in all_tickets_chart if r.get('created_at') and str(r['created_at']).startswith(date_str)))

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "rows": rows,
            "stats": stats,
            "current_status": status,
            "search": q,
            "flashes": pop_flashes(request),
            "amount_from_plan": amount_from_plan,
            "chart_labels": chart_labels,
            "chart_orders": chart_orders,
            "chart_users": chart_users,
            "chart_support": chart_support,
            "date_filter": date_filter,
            "start_date": start_date,
            "end_date": end_date,
        },
    )


# ==========================================================
#  📊 API لجلب بيانات الرسم البياني فقط (بدون تحديث الصفحة)
# ==========================================================
@app.get("/api/chart-data")
async def api_chart_data(
    request: Request, 
    date_filter: str = "this_week", 
    start_date: str = "", 
    end_date: str = ""
):
    if not request.session.get("user"):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    today = datetime.now(timezone.utc).date()
    start_d = today - timedelta(days=7) 
    end_d = today

    if date_filter == "today":
        start_d = today
    elif date_filter == "yesterday":
        start_d = today - timedelta(days=1)
        end_d = start_d
    elif date_filter == "this_week":
        start_d = today - timedelta(days=7)
    elif date_filter == "this_month":
        start_d = today.replace(day=1)
    elif date_filter == "this_year":
        start_d = today.replace(month=1, day=1)
    elif date_filter == "custom" and start_date and end_date:
        try:
            start_d = datetime.strptime(start_date, "%Y-%m-%d").date()
            end_d = datetime.strptime(end_date, "%Y-%m-%d").date()
        except Exception:
            pass 

    if end_d < start_d:
        start_d, end_d = end_d, start_d
        
    delta_days = (end_d - start_d).days + 1
    if delta_days > 366:
        delta_days = 366
        start_d = end_d - timedelta(days=366)

    chart_labels, chart_orders, chart_users, chart_support = [], [], [], []
    ar_days = {0: 'الاثنين', 1: 'الثلاثاء', 2: 'الأربعاء', 3: 'الخميس', 4: 'الجمعة', 5: 'السبت', 6: 'الأحد'}
    
    try:
        all_subs_chart = sb.list_subscriptions()
        all_users_chart = sb.list_users()
        all_tickets_chart = sb.list_support_tickets()
    except Exception:
        all_subs_chart, all_users_chart, all_tickets_chart = [], [], []

    for i in range(delta_days):
        current_date = start_d + timedelta(days=i)
        date_str = current_date.strftime('%Y-%m-%d')
        label = ar_days.get(current_date.weekday(), date_str) if delta_days <= 14 else current_date.strftime('%m-%d')
        chart_labels.append(label)
        
        chart_orders.append(sum(1 for r in all_subs_chart if r.get('created_at') and str(r['created_at']).startswith(date_str)))
        chart_users.append(sum(1 for r in all_users_chart if r.get('last_seen_at') and str(r['last_seen_at']).startswith(date_str)))
        chart_support.append(sum(1 for r in all_tickets_chart if r.get('created_at') and str(r['created_at']).startswith(date_str)))

    return JSONResponse({
        "labels": chart_labels,
        "orders": chart_orders,
        "users": chart_users,
        "support": chart_support
    })


@app.get("/request/{sub_id}", response_class=HTMLResponse)
async def request_detail(request: Request, sub_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect

    try:
        sb.refresh_expired_subscriptions()
    except Exception:
        pass

    row = sb.get_subscription(sub_id)
    if not row:
        flash(request, "الطلب غير موجود", "error")
        return RedirectResponse("/dashboard", status_code=303)

    return templates.TemplateResponse(
        "request_detail.html",
        {
            "request": request,
            "row": row,
            "flashes": pop_flashes(request),
            "amount_from_plan": amount_from_plan,
            "duration_from_plan": duration_from_plan,
        },
    )


@app.post("/request/{sub_id}/confirm-payment")
async def confirm_payment(request: Request, sub_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect
    try:
        sb.update_subscription(sub_id, {"payment_confirmed": True})
        flash(request, "✅ تم تأكيد الدفع", "success")
    except Exception as e:
        flash(request, f"خطأ: {e}", "error")
    return RedirectResponse(f"/request/{sub_id}", status_code=303)


@app.post("/request/{sub_id}/send-code")
async def send_code(
    request: Request,
    sub_id: str,
    duration_days: int = Form(0),
    duration_hours: int = Form(0),
):
    redirect = require_login(request)
    if redirect:
        return redirect

    row = sb.get_subscription(sub_id)
    if not row:
        flash(request, "الطلب غير موجود", "error")
        return RedirectResponse("/dashboard", status_code=303)

    if not row.get("payment_confirmed"):
        flash(request, "⚠️ يجب تأكيد الدفع أولاً", "error")
        return RedirectResponse(f"/request/{sub_id}", status_code=303)

    total_hours = (duration_days * 24) + duration_hours
    if total_hours <= 0:
        flash(request, "⚠️ المدة يجب أن تكون أكبر من صفر", "error")
        return RedirectResponse(f"/request/{sub_id}", status_code=303)
    if total_hours > 87600:
        flash(request, "⚠️ المدة كبيرة جداً", "error")
        return RedirectResponse(f"/request/{sub_id}", status_code=303)

    code = row.get("activation_code") or generate_activation_code()
    now = datetime.now(timezone.utc)

    current_expires = row.get("expires_at")
    if isinstance(current_expires, str):
        try:
            current_expires = datetime.fromisoformat(
                current_expires.replace("Z", "+00:00")
            )
        except Exception:
            current_expires = None
    if current_expires and current_expires.tzinfo is None:
        current_expires = current_expires.replace(tzinfo=timezone.utc)

    base_dt = current_expires if (current_expires and current_expires > now) else now
    expires_preview = (base_dt + timedelta(hours=total_hours)).strftime(
        "%Y-%m-%d  %H:%M"
    )

    if duration_days > 0 and duration_hours > 0:
        duration_text = f"{duration_days} يوم و {duration_hours} ساعة"
    elif duration_days > 0:
        duration_text = f"{duration_days} يوم"
    else:
        duration_text = f"{duration_hours} ساعة"

    ok_email, msg_email = await run_in_threadpool(
        send_activation_email,
        row["email"],
        row.get("full_name", "عزيزي العميل"),
        code,
        plan_label(row.get("plan", "monthly")),
        duration_text,
        expires_preview,
    )

    phone = row.get("phone")
    ok_wa = False
    msg_wa = "لا يوجد رقم هاتف مسجل"
    
    if phone:
        message_text = (
            f"مرحباً {row.get('full_name', 'عزيزي العميل')}،\n\n"
            f"كود التفعيل الخاص بك هو: {code}\n\n"
            f"نوع الاشتراك: {plan_label(row.get('plan', 'monthly'))}\n"
            f"المدة: {duration_text}\n"
            f"صالح حتى: {expires_preview}\n\n"
            f"يرجى الاحتفاظ بهذا الكود."
        )
        ok_wa, msg_wa = await run_in_threadpool(
            send_whatsapp_message,
            phone, 
            message_text
        )

    if not ok_email and not ok_wa:
        flash(request, f"❌ فشل الإرسال تماماً. الإيميل: {msg_email} | واتساب: {msg_wa}", "error")
        return RedirectResponse(f"/request/{sub_id}", status_code=303)
    elif not ok_email:
        flash(request, f"⚠️ تم إرسال الواتساب، لكن فشل الإيميل: {msg_email}", "error")
    elif not ok_wa:
        flash(request, f"⚠️ تم إرسال الإيميل، لكن مشكلة في الواتساب: {msg_wa}", "error")
    else:
        flash(request, f"✅ تم إرسال الكود إلى الإيميل والواتساب بنجاح", "success")

    try:
        sb.update_subscription(sub_id, {
            "activation_code": code,
            "code_sent_at": now.isoformat(),
            "duration_hours": total_hours,
            "status": "approved",
        })
    except Exception as e:
        flash(request, f"⚠️ تم الإرسال لكن فشل التحديث: {e}", "error")
        return RedirectResponse(f"/request/{sub_id}", status_code=303)

    return RedirectResponse(f"/request/{sub_id}", status_code=303)


@app.post("/request/{sub_id}/reject")
async def reject_request(request: Request, sub_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect
    try:
        sb.update_subscription(sub_id, {"status": "rejected"})
        flash(request, "تم رفض الطلب", "success")
    except Exception as e:
        flash(request, f"خطأ: {e}", "error")
    return RedirectResponse(f"/request/{sub_id}", status_code=303)


@app.post("/request/{sub_id}/notes")
async def update_notes(
    request: Request,
    sub_id: str,
    notes: str = Form(""),
):
    redirect = require_login(request)
    if redirect:
        return redirect
    try:
        sb.update_subscription(sub_id, {"notes": notes.strip()})
        flash(request, "تم حفظ الملاحظات", "success")
    except Exception as e:
        flash(request, f"خطأ: {e}", "error")
    return RedirectResponse(f"/request/{sub_id}", status_code=303)


# ==========================================================
#  👥 المستخدمون
# ==========================================================
@app.get("/users", response_class=HTMLResponse)
async def users_list(request: Request, q: str = ""):
    redirect = require_login(request)
    if redirect:
        return redirect
    try:
        rows = sb.list_customers(search=q.strip() or None)
        stats = sb.get_customers_stats()
    except Exception as e:
        flash(request, f"خطأ في جلب المستخدمين: {e}", "error")
        rows = []
        stats = {"total": 0, "online": 0, "offline": 0}
    return templates.TemplateResponse(
        "users_list.html",
        {
            "request": request,
            "rows": rows,
            "stats": stats,
            "search": q,
            "flashes": pop_flashes(request),
        },
    )


@app.get("/users/{machine_id}", response_class=HTMLResponse)
async def user_detail(request: Request, machine_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect

    row = sb.get_user(machine_id)
    customer = sb.get_customer_by_machine(machine_id)

    if not row and not customer:
        flash(request, "المستخدم غير موجود", "error")
        return RedirectResponse("/users", status_code=303)

    if not row:
        row = {
            "machine_id": machine_id,
            "full_name": customer.get("full_name"),
            "email": customer.get("email"),
            "phone": customer.get("phone"),
            "ip_address": customer.get("ip_address"),
            "city": customer.get("city"),
            "country": customer.get("country"),
            "hostname": customer.get("hostname"),
            "os_info": customer.get("os_info"),
            "app_version": customer.get("app_version"),
            "last_seen_at": customer.get("last_seen_at"),
        }

    backups = sb.list_backups(machine_id)
    for b in backups:
        b["download_url"] = sb.get_backup_signed_url(b.get("file_path", ""))

    notifications = sb.list_user_notifications(machine_id)
    subscription = sb.get_user_subscription(machine_id)

    account_id = (customer or {}).get("account_id")
    active_device = sb.get_active_device(account_id) if account_id else None

    try:
        renewals = [
            r for r in sb.list_customer_renewals(
                account_id=account_id, machine_id=machine_id
            )
            if r.get("is_renewal")
        ]
    except Exception:
        renewals = []

    return templates.TemplateResponse(
        "user_detail.html",
        {
            "request": request,
            "user": row,
            "customer": customer or {},
            "active_device": active_device,
            "verified": _is_verified(request, machine_id),
            "pending_code": _pending_code(request, machine_id),
            "backups": backups,
            "notifications": notifications,
            "subscription": subscription,
            "renewals": renewals,
            "flashes": pop_flashes(request),
        },
    )


@app.post("/users/{machine_id}/reset-password")
async def user_send_reset_code(request: Request, machine_id: str):
    """إرسال رمز إعادة تعيين كلمة المرور إلى العميل."""
    redirect = require_login(request)
    if redirect:
        return redirect

    customer = sb.get_customer_by_machine(machine_id)
    email = (customer or {}).get("email")

    if not email:
        flash(request, "⚠️ لا يوجد بريد إلكتروني مسجل لهذا العميل", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    ok, res = sb.send_password_reset_code(email)

    if ok:
        res = res or {}
        channels = []
        if res.get("sent_email"):
            channels.append("الإيميل")
        if res.get("sent_whatsapp"):
            channels.append("الواتساب")
        via = " و".join(channels) if channels else "القنوات المتاحة"
        flash(
            request,
            f"✅ تم إرسال رمز إعادة التعيين إلى {email} عبر {via}",
            "success",
        )
    else:
        flash(
            request,
            f"❌ {(res or {}).get('error') or 'فشل إرسال الرمز'}",
            "error",
        )

    return RedirectResponse(f"/users/{machine_id}", status_code=303)


@app.post("/users/{machine_id}/release-device")
async def user_release_device(request: Request, machine_id: str):
    """تحرير الجهاز المحجوز ليتمكن العميل من الدخول من جهاز آخر."""
    redirect = require_login(request)
    if redirect:
        return redirect

    customer = sb.get_customer_by_machine(machine_id)
    account_id = (customer or {}).get("account_id")

    ok, res = sb.release_device(
        machine_id=machine_id, account_id=account_id, reason="admin"
    )

    if ok:
        flash(
            request,
            "✅ تم تحرير الجهاز — يمكن للعميل الدخول من جهاز آخر الآن",
            "success",
        )
    else:
        flash(
            request,
            f"❌ {(res or {}).get('message') or 'فشل تحرير الجهاز'}",
            "error",
        )

    return RedirectResponse(f"/users/{machine_id}", status_code=303)


# ==========================================================
#  🔐 التحقق من هوية العميل
# ==========================================================
@app.post("/users/{machine_id}/send-verify-code")
async def user_send_verify_code(request: Request, machine_id: str):
    """يرسل رمز تحقق إلى إيميل العميل وهاتفه (واتساب) معاً."""
    redirect = require_login(request)
    if redirect:
        return redirect

    customer = sb.get_customer_by_machine(machine_id)
    if not customer:
        flash(request, "المستخدم غير موجود", "error")
        return RedirectResponse("/users", status_code=303)

    email = (customer.get("email") or "").strip()
    phone = (customer.get("phone") or "").strip()
    name = customer.get("full_name") or ""

    if not email and not phone:
        flash(request, "⚠️ لا يوجد بريد أو هاتف مسجّل لهذا العميل", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    code = _gen_verify_code()
    request.session["verify"] = {
        "code": code,
        "mid": machine_id,
        "at": _utc_now().isoformat(),
    }

    sent = []
    failed = []

    if email:
        ok, _msg = await run_in_threadpool(
            send_verify_code_email, email, name, code
        )
        (sent if ok else failed).append("الإيميل")

    if phone:
        wa_text = (
            f"رمز التحقق الخاص بك: {code}\n"
            "صالح لمدة 15 دقيقة.\n"
            "أعطه لموظف الدعم فقط للتحقق من هويتك."
        )
        ok, _msg = await run_in_threadpool(
            send_whatsapp_message, phone, wa_text
        )
        (sent if ok else failed).append("الواتساب")

    if not sent:
        request.session.pop("verify", None)
        flash(
            request,
            f"❌ فشل إرسال الرمز عبر: {' و'.join(failed)}",
            "error",
        )
    else:
        extra = f" (فشل: {' و'.join(failed)})" if failed else ""
        flash(
            request,
            f"✅ أُرسل رمز التحقق عبر {' و'.join(sent)}{extra} — "
            f"الرمز: {code}",
            "success",
        )

    return RedirectResponse(f"/users/{machine_id}", status_code=303)


@app.post("/users/{machine_id}/check-verify-code")
async def user_check_verify_code(
    request: Request,
    machine_id: str,
    code: str = Form(""),
):
    """يتحقق من الرمز الذي أرسله العميل لموظف الدعم."""
    redirect = require_login(request)
    if redirect:
        return redirect

    v = request.session.get("verify") or {}
    if not v or v.get("mid") != machine_id:
        flash(request, "⚠️ أرسل رمز تحقق أولاً", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    try:
        at = datetime.fromisoformat(v.get("at") or "")
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if (_utc_now() - at).total_seconds() >= VERIFY_TTL_SECONDS:
            request.session.pop("verify", None)
            flash(request, "⌛ انتهت صلاحية الرمز — أرسل رمزاً جديداً", "error")
            return RedirectResponse(f"/users/{machine_id}", status_code=303)
    except Exception:
        pass

    if (code or "").strip() != str(v.get("code")):
        flash(request, "❌ الرمز غير صحيح", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    request.session["verified"] = {
        "mid": machine_id,
        "at": _utc_now().isoformat(),
    }
    request.session.pop("verify", None)
    flash(
        request,
        "✅ تم التحقق من هوية العميل — يمكنك الآن تغيير البيانات",
        "success",
    )
    return RedirectResponse(f"/users/{machine_id}", status_code=303)


@app.post("/users/{machine_id}/change-email")
async def user_change_email(
    request: Request,
    machine_id: str,
    new_email: str = Form(""),
):
    redirect = require_login(request)
    if redirect:
        return redirect

    if not _is_verified(request, machine_id):
        flash(request, "⚠️ يجب التحقق من هوية العميل أولاً", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    email = (new_email or "").strip().lower()
    if "@" not in email or "." not in email:
        flash(request, "⚠️ بريد إلكتروني غير صحيح", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    customer = sb.get_customer_by_machine(machine_id) or {}
    ok, res = sb.change_account_email(
        customer.get("account_id"),
        customer.get("auth_user_id"),
        email,
        machine_id=machine_id,
    )

    if ok:
        flash(request, f"✅ تم تحديث البريد إلى {email}", "success")
    else:
        flash(
            request,
            f"❌ {(res or {}).get('error') or 'تعذّر تحديث البريد'}",
            "error",
        )

    return RedirectResponse(f"/users/{machine_id}", status_code=303)


@app.post("/users/{machine_id}/change-phone")
async def user_change_phone(
    request: Request,
    machine_id: str,
    new_phone: str = Form(""),
    country_code: str = Form(""),
):
    redirect = require_login(request)
    if redirect:
        return redirect

    if not _is_verified(request, machine_id):
        flash(request, "⚠️ يجب التحقق من هوية العميل أولاً", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    phone = (new_phone or "").strip()
    if len("".join(ch for ch in phone if ch.isdigit())) < 6:
        flash(request, "⚠️ رقم هاتف غير صحيح", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    customer = sb.get_customer_by_machine(machine_id) or {}
    ok, res = sb.change_account_phone(
        customer.get("account_id"),
        phone,
        country_code,
        machine_id=machine_id,
    )

    if ok:
        flash(request, f"✅ تم تحديث الهاتف إلى {phone}", "success")
    else:
        flash(
            request,
            f"❌ {(res or {}).get('error') or 'تعذّر تحديث الهاتف'}",
            "error",
        )

    return RedirectResponse(f"/users/{machine_id}", status_code=303)


# ==========================================================
#  🚪 إنهاء جلسة العميل
# ==========================================================
@app.post("/users/{machine_id}/end-session")
async def user_end_session(request: Request, machine_id: str):
    """إنهاء جلسة الدخول: يحرّر الجهاز ويُفصل البرنامج عند أول اتصال."""
    redirect = require_login(request)
    if redirect:
        return redirect

    if not _is_verified(request, machine_id):
        flash(
            request,
            "⚠️ يجب التحقق من هوية العميل أولاً قبل إنهاء الجلسة",
            "error",
        )
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    customer = sb.get_customer_by_machine(machine_id) or {}
    ok, res = sb.release_device(
        machine_id=machine_id,
        account_id=customer.get("account_id"),
        reason="admin_end_session",
    )

    if ok:
        flash(
            request,
            "✅ تم إنهاء الجلسة — سيفصل البرنامج عند أول اتصال بالإنترنت، "
            "ويمكن للعميل تسجيل الدخول من جديد",
            "success",
        )
    else:
        flash(
            request,
            f"❌ {(res or {}).get('message') or 'تعذّر إنهاء الجلسة'}",
            "error",
        )

    return RedirectResponse(f"/users/{machine_id}", status_code=303)


@app.post("/users/{machine_id}/notify")
async def user_send_notify(
    request: Request,
    machine_id: str,
    title: str = Form(...),
    body: str = Form(""),
    kind: str = Form("info"),
):
    redirect = require_login(request)
    if redirect:
        return redirect
    try:
        sb.send_user_notification(
            machine_id,
            title.strip(),
            body.strip(),
            kind.strip() or "info",
            created_by=request.session.get("user", "admin"),
        )
        flash(request, "✅ تم إرسال الإشعار", "success")
    except Exception as e:
        flash(request, f"خطأ: {e}", "error")
    return RedirectResponse(f"/users/{machine_id}", status_code=303)


@app.post("/users/{machine_id}/refresh")
async def user_request_refresh(request: Request, machine_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect
    try:
        ok = sb.request_user_refresh(machine_id)
        if ok:
            flash(request, "✅ سيصل تحديث الموقع خلال 10 دقائق", "success")
        else:
            flash(request, "❌ فشل الطلب", "error")
    except Exception as e:
        flash(request, f"خطأ: {e}", "error")
    return RedirectResponse(f"/users/{machine_id}", status_code=303)


@app.post("/users/{machine_id}/renew")
async def user_renew_subscription(
    request: Request,
    machine_id: str,
    extra_days: int = Form(0),
    extra_hours: int = Form(0),
):
    redirect = require_login(request)
    if redirect:
        return redirect

    admin = request.session.get("user", "admin")
    ok, result = sb.renew_user_subscription(
        machine_id,
        extra_days=extra_days,
        extra_hours=extra_hours,
        admin=admin,
    )

    if ok:
        from utils import format_dt
        new_exp = result.get("new_expires_at") or ""
        flash(request, f"✅ تم التجديد حتى {format_dt(new_exp)}", "success")
    else:
        flash(request, f"❌ {result.get('message', 'فشل التجديد')}", "error")

    return RedirectResponse(f"/users/{machine_id}", status_code=303)


@app.post("/users/{machine_id}/terminate")
async def user_terminate_subscription(
    request: Request,
    machine_id: str,
    reason: str = Form(...),
):
    redirect = require_login(request)
    if redirect:
        return redirect

    if not reason.strip():
        flash(request, "⚠️ السبب مطلوب", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    admin = request.session.get("user", "admin")
    ok, result = sb.terminate_user_subscription(
        machine_id, reason.strip(), admin=admin
    )
    if ok:
        flash(
            request,
            "🛑 تم الإنهاء — سيفصل الاشتراك عند أول اتصال للتطبيق",
            "success",
        )
    else:
        flash(request, f"❌ {result.get('message', 'فشل الإنهاء')}", "error")

    return RedirectResponse(f"/users/{machine_id}", status_code=303)


@app.post("/users/{machine_id}/reactivate")
async def user_reactivate_subscription(request: Request, machine_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect
    ok, result = sb.reactivate_user_subscription(machine_id)
    if ok:
        flash(request, "✅ تم إلغاء الإنهاء", "success")
    else:
        flash(request, f"❌ {result.get('message', 'فشل')}", "error")
    return RedirectResponse(f"/users/{machine_id}", status_code=303)


# ==========================================================
#  🆘 الدعم الفني
# ==========================================================
@app.get("/support", response_class=HTMLResponse)
async def support_list(request: Request, status: str = "", q: str = ""):
    redirect = require_login(request)
    if redirect:
        return redirect
    try:
        rows = sb.list_support_tickets(
            status=status or None,
            search=q.strip() or None,
        )
        stats = sb.get_support_stats()
    except Exception as e:
        flash(request, f"خطأ في جلب التذاكر: {e}", "error")
        rows = []
        stats = {
            "total": 0, "open_count": 0, "waiting_count": 0,
            "resolved_count": 0, "closed_count": 0, "unread_count": 0,
        }
    return templates.TemplateResponse(
        "support_list.html",
        {
            "request": request,
            "rows": rows,
            "stats": stats,
            "current_status": status,
            "search": q,
            "flashes": pop_flashes(request),
        },
    )


@app.get("/support/stats-json")
async def support_stats_json(request: Request):
    redirect = require_login(request)
    if redirect:
        return JSONResponse({"unread_count": 0}, status_code=401)
    try:
        stats = sb.get_support_stats()
        return JSONResponse({
            "unread_count": int(stats.get("unread_count", 0) or 0),
        })
    except Exception:
        return JSONResponse({"unread_count": 0})


@app.get("/support/{ticket_id}/messages-since")
async def support_messages_since(
    request: Request, ticket_id: str, since_id: int = 0
):
    """رسائل جديدة فقط — لل تحديث التلقائي في نافذة المحادثة."""
    redirect = require_login(request)
    if redirect:
        return redirect
    try:
        rows = sb.get_support_messages(ticket_id, since_id=since_id)
        return {"messages": rows}
    except Exception:
        return {"messages": []}


@app.get("/support/{ticket_id}", response_class=HTMLResponse)
async def support_detail(request: Request, ticket_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect
    ticket = sb.get_support_ticket(ticket_id)
    if not ticket:
        flash(request, "التذكرة غير موجودة", "error")
        return RedirectResponse("/support", status_code=303)
    messages = sb.get_support_messages(ticket_id)
    try:
        sb.mark_support_read_by_admin(ticket_id)
    except Exception:
        pass
    return templates.TemplateResponse(
        "support_detail.html",
        {
            "request": request,
            "ticket": ticket,
            "messages": messages,
            "flashes": pop_flashes(request),
        },
    )


@app.post("/support/{ticket_id}/send")
async def support_send(
    request: Request,
    ticket_id: str,
    message: str = Form(""),
):
    redirect = require_login(request)
    if redirect:
        return redirect
    text = (message or "").strip()
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"

    if text:
        try:
            msg_id = sb.admin_send_support_message(ticket_id, text)
            if is_ajax:
                return JSONResponse({"ok": True, "id": msg_id})
            flash(request, "✅ تم الإرسال", "success")
        except Exception as e:
            if is_ajax:
                return JSONResponse(
                    {"ok": False, "error": str(e)}, status_code=500
                )
            flash(request, f"خطأ: {e}", "error")

    if is_ajax:
        return JSONResponse({"ok": True})
    return RedirectResponse(f"/support/{ticket_id}", status_code=303)


@app.post("/support/{ticket_id}/send-code")
async def support_send_code(
    request: Request,
    ticket_id: str,
    duration_hours: int = Form(0),
    custom_note: str = Form(""),
):
    redirect = require_login(request)
    if redirect:
        return redirect
    if duration_hours <= 0:
        flash(request, "⚠️ المدة مطلوبة", "error")
        return RedirectResponse(f"/support/{ticket_id}", status_code=303)
    try:
        result = sb.create_allow_code(
            ticket_id, duration_hours, (custom_note or "").strip()
        )
        if result:
            flash(request, f"✅ تم إصدار الكود: {result['code']}", "success")
        else:
            flash(request, "❌ فشل إصدار الكود", "error")
    except Exception as e:
        flash(request, f"خطأ: {e}", "error")
    return RedirectResponse(f"/support/{ticket_id}", status_code=303)


@app.post("/support/{ticket_id}/close")
async def support_close(request: Request, ticket_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect
    try:
        sb.close_support_ticket(ticket_id, resolved=True)
        flash(request, "✅ تم إغلاق التذكرة", "success")
    except Exception as e:
        flash(request, f"خطأ: {e}", "error")
    return RedirectResponse(f"/support/{ticket_id}", status_code=303)


@app.post("/support/{ticket_id}/reopen")
async def support_reopen(request: Request, ticket_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect
    try:
        sb.reopen_support_ticket(ticket_id)
        flash(request, "✅ تم إعادة فتح التذكرة", "success")
    except Exception as e:
        flash(request, f"خطأ: {e}", "error")
    return RedirectResponse(f"/support/{ticket_id}", status_code=303)
# ==========================================================
#  ✉️ إعادة إرسال كود التفعيل (بشكل منفصل)
# ==========================================================
@app.post("/users/{machine_id}/resend-email")
async def user_resend_email(request: Request, machine_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect

    sub = sb.get_user_subscription(machine_id)
    if not sub or not sub.get("activation_code"):
        flash(request, "⚠️ لا يوجد كود تفعيل لإرساله", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    row = sb.get_user(machine_id)
    if not row or not row.get("email"):
        flash(request, "⚠️ لا يوجد بريد إلكتروني مسجل", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    # نرسل الإيميل فقط
    ok_email, msg_email = await run_in_threadpool(
        send_activation_email,
        row["email"],
        row.get("full_name", "عزيزي العميل"),
        sub["activation_code"],
        plan_label(sub.get("plan", "monthly")),
        "مدة مخصصة",  # يمكنك تعديل هذا النص حسب رغبتك
        format_dt(sub.get("expires_at")) if sub.get("expires_at") else "غير محدد",
    )

    if ok_email:
        flash(request, "✅ تم إعادة إرسال الكود عبر الإيميل بنجاح", "success")
    else:
        flash(request, f"❌ فشل إرسال الإيميل: {msg_email}", "error")

    return RedirectResponse(f"/users/{machine_id}", status_code=303)


@app.post("/users/{machine_id}/resend-whatsapp")
async def user_resend_whatsapp(request: Request, machine_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect

    sub = sb.get_user_subscription(machine_id)
    if not sub or not sub.get("activation_code"):
        flash(request, "⚠️ لا يوجد كود تفعيل لإرساله", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    row = sb.get_user(machine_id)
    if not row or not row.get("phone"):
        flash(request, "⚠️ لا يوجد رقم هاتف مسجل", "error")
        return RedirectResponse(f"/users/{machine_id}", status_code=303)

    # نرسل الواتساب فقط
    message_text = (
        f"مرحباً {row.get('full_name', 'عزيزي العميل')}،\n\n"
        f"كود التفعيل الخاص بك هو: {sub['activation_code']}\n\n"
        f"يرجى الاحتفاظ بهذا الكود."
    )
    ok_wa, msg_wa = await run_in_threadpool(
        send_whatsapp_message,
        row["phone"], 
        message_text
    )

    if ok_wa:
        flash(request, "✅ تم إعادة إرسال الكود عبر الواتساب بنجاح", "success")
    else:
        flash(request, f"❌ فشل إرسال الواتساب: {msg_wa}", "error")

    return RedirectResponse(f"/users/{machine_id}", status_code=303)
# ==========================================================
#  ✉️ إعادة إرسال كود التفعيل من صفحة الطلب
# ==========================================================
@app.post("/request/{sub_id}/resend-email")
async def request_resend_email(request: Request, sub_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect

    row = sb.get_subscription(sub_id)
    if not row or not row.get("activation_code"):
        flash(request, "⚠️ لا يوجد كود تفعيل لإرساله", "error")
        return RedirectResponse(f"/request/{sub_id}", status_code=303)

    # حساب المدة النصية
    duration_text = "مدة مخصصة"
    if row.get("duration_hours"):
        d = row["duration_hours"] // 24
        h = row["duration_hours"] % 24
        if d > 0 and h > 0: duration_text = f"{d} يوم و {h} ساعة"
        elif d > 0: duration_text = f"{d} يوم"
        else: duration_text = f"{h} ساعة"

    ok_email, msg_email = await run_in_threadpool(
        send_activation_email,
        row["email"],
        row.get("full_name", "عزيزي العميل"),
        row["activation_code"],
        plan_label(row.get("plan", "monthly")),
        duration_text,
        format_dt(row.get("expires_at")) if row.get("expires_at") else "غير محدد",
    )

    if ok_email:
        flash(request, "✅ تم إعادة إرسال الكود عبر الإيميل بنجاح", "success")
    else:
        flash(request, f"❌ فشل إرسال الإيميل: {msg_email}", "error")

    return RedirectResponse(f"/request/{sub_id}", status_code=303)


@app.post("/request/{sub_id}/resend-whatsapp")
async def request_resend_whatsapp(request: Request, sub_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect

    row = sb.get_subscription(sub_id)
    if not row or not row.get("activation_code"):
        flash(request, "⚠️ لا يوجد كود تفعيل لإرساله", "error")
        return RedirectResponse(f"/request/{sub_id}", status_code=303)

    phone = row.get("phone")
    if not phone:
        flash(request, "⚠️ لا يوجد رقم هاتف مسجل لهذا الطلب", "error")
        return RedirectResponse(f"/request/{sub_id}", status_code=303)

    message_text = (
        f"مرحباً {row.get('full_name', 'عزيزي العميل')}،\n\n"
        f"كود التفعيل الخاص بك هو: {row['activation_code']}\n\n"
        f"يرجى الاحتفاظ بهذا الكود."
    )
    
    ok_wa, msg_wa = await run_in_threadpool(
        send_whatsapp_message,
        phone, 
        message_text
    )

    if ok_wa:
        flash(request, "✅ تم إعادة إرسال الكود عبر الواتساب بنجاح", "success")
    else:
        flash(request, f"❌ فشل إرسال الواتساب: {msg_wa}", "error")

    return RedirectResponse(f"/request/{sub_id}", status_code=303)


# ==========================================================
#  تشغيل
# ==========================================================
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "admin:app",
        host=settings.ADMIN_HOST,
        port=settings.ADMIN_PORT,
        reload=False,
    )