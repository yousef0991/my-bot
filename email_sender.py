"""
إرسال إيميلات التفعيل — نسخة احترافية ضد السبام.

- يدعم: Resend API (الأفضل) + Gmail SMTP (احتياطي)
- multipart/alternative: نسخة نصية + HTML
- Headers احترافية (Message-ID, List-Unsubscribe, Reply-To)
- قالب نظيف بدون صور base64
"""
from __future__ import annotations

import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import make_msgid, formatdate, formataddr
import json
import urllib.request
import urllib.error

from config import settings


# ==========================================================
#  إعدادات
# ==========================================================
RESEND_API_KEY = getattr(settings, "RESEND_API_KEY", "") or ""
RESEND_FROM = getattr(
    settings,
    "RESEND_FROM",
    "ACCOUNTING PRO <onboarding@resend.dev>",
)

# ==========================================================
#  قالب HTML احترافي
# ==========================================================
def build_email_html(
    full_name: str,
    activation_code: str,
    plan_label: str,
    duration_text: str,
    expires_preview: str,
) -> str:
    first_name = full_name.strip().split()[0] if full_name.strip() else "عزيزي"

    return f"""<!DOCTYPE html>
<html dir="rtl" lang="ar">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>معلومات حسابك</title>
</head>
<body style="margin:0; padding:0; background:#F1F5F9;
             font-family: -apple-system, 'Segoe UI', Tahoma, Arial, sans-serif;">

  <!-- Wrapper -->
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="background:#F1F5F9; padding:40px 16px;">
    <tr>
      <td align="center">

        <!-- Card -->
        <table role="presentation" width="600" cellpadding="0" cellspacing="0"
               style="max-width:600px; background:#FFFFFF;
                      border:1px solid #E2E8F0; border-radius:12px;">

          <!-- Accent bar -->
          <tr>
            <td style="height:5px; background:#F97316;
                       border-top-left-radius:12px;
                       border-top-right-radius:12px;"></td>
          </tr>

          <!-- Header -->
          <tr>
            <td style="padding:32px 40px 20px 40px; text-align:center;">
              <p style="margin:0; font-size:20px; font-weight:700;
                        color:#0F172A; letter-spacing:0.5px;">
                ACCOUNTING PRO
              </p>
              <p style="margin:4px 0 0 0; font-size:11px;
                        color:#94A3B8; letter-spacing:2px;">
                ACCOUNTING SYSTEM
              </p>
            </td>
          </tr>

          <!-- Greeting -->
          <tr>
            <td style="padding:24px 40px 8px 40px;">
              <h2 style="margin:0 0 10px 0; color:#0F172A;
                         font-size:18px; font-weight:700;">
                مرحباً {first_name}،
              </h2>
              <p style="margin:0; color:#475569; font-size:14px;
                        line-height:24px;">
                شكراً لاشتراكك في نظام ACCOUNTING PRO.
                فيما يلي معلومات حسابك وكود الدخول الخاص بك.
              </p>
            </td>
          </tr>

          <!-- Code box -->
          <tr>
            <td style="padding:24px 40px 8px 40px;">
              <table role="presentation" width="100%" cellpadding="0"
                     cellspacing="0"
                     style="background:#FFF7ED; border:1px solid #FFEDD5;
                            border-radius:10px;">
                <tr>
                  <td style="padding:24px 20px; text-align:center;">
                    <p style="margin:0 0 12px 0; color:#9A3412;
                              font-size:12px; font-weight:600;
                              letter-spacing:1px;">
                      ACCESS CODE
                    </p>
                    <p style="margin:0; font-family:'Courier New', monospace;
                              font-size:22px; font-weight:700;
                              color:#0F172A; letter-spacing:3px;
                              word-break:break-all;">
                      {activation_code}
                    </p>
                    <p style="margin:14px 0 0 0; color:#94A3B8;
                              font-size:11px;">
                      للاستخدام مرة واحدة على الجهاز المسجَّل
                    </p>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Details -->
          <tr>
            <td style="padding:24px 40px 8px 40px;">
              <h3 style="margin:0 0 12px 0; color:#0F172A;
                         font-size:14px; font-weight:700;">
                تفاصيل الحساب
              </h3>
              <table role="presentation" width="100%" cellpadding="0"
                     cellspacing="0"
                     style="border-collapse:collapse;">
                <tr>
                  <td style="padding:10px 0; color:#64748B;
                             font-size:13px; width:45%;
                             border-bottom:1px solid #F1F5F9;">
                    الاشتراك
                  </td>
                  <td style="padding:10px 0; color:#0F172A;
                             font-size:13px; font-weight:600;
                             border-bottom:1px solid #F1F5F9;">
                    {plan_label}
                  </td>
                </tr>
                <tr>
                  <td style="padding:10px 0; color:#64748B;
                             font-size:13px;
                             border-bottom:1px solid #F1F5F9;">
                    المدة
                  </td>
                  <td style="padding:10px 0; color:#0F172A;
                             font-size:13px; font-weight:600;
                             border-bottom:1px solid #F1F5F9;">
                    {duration_text}
                  </td>
                </tr>
                <tr>
                  <td style="padding:10px 0; color:#64748B;
                             font-size:13px;">
                    صالح حتى
                  </td>
                  <td style="padding:10px 0; color:#F97316;
                             font-size:13px; font-weight:700;">
                    {expires_preview}
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Steps -->
          <tr>
            <td style="padding:16px 40px 8px 40px;">
              <h3 style="margin:0 0 12px 0; color:#0F172A;
                         font-size:14px; font-weight:700;">
                خطوات الاستخدام
              </h3>
              <table role="presentation" width="100%" cellpadding="0"
                     cellspacing="0">
                <tr>
                  <td style="padding:6px 0; color:#475569;
                             font-size:13px; line-height:22px;">
                    1. افتح تطبيق ACCOUNTING PRO على جهازك.
                  </td>
                </tr>
                <tr>
                  <td style="padding:6px 0; color:#475569;
                             font-size:13px; line-height:22px;">
                    2. اختر «لدي كود التفعيل».
                  </td>
                </tr>
                <tr>
                  <td style="padding:6px 0; color:#475569;
                             font-size:13px; line-height:22px;">
                    3. الصق الكود أعلاه ثم اضغط «تفعيل».
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Note -->
          <tr>
            <td style="padding:20px 40px 8px 40px;">
              <table role="presentation" width="100%" cellpadding="0"
                     cellspacing="0"
                     style="background:#F8FAFC; border:1px solid #E2E8F0;
                            border-radius:8px;">
                <tr>
                  <td style="padding:14px 18px;">
                    <p style="margin:0; color:#64748B;
                              font-size:12px; line-height:20px;">
                      <strong style="color:#0F172A;">
                        ملاحظة:
                      </strong>
                      الكود صالح لمرة واحدة فقط. لا تشاركه مع أحد.
                      إذا واجهت أي مشكلة، تواصل معنا.
                    </p>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Support -->
          <tr>
            <td style="padding:20px 40px 8px 40px;
                       text-align:center;">
              <p style="margin:0; color:#94A3B8; font-size:12px;">
                للدعم والاستفسار:
              </p>
              <p style="margin:6px 0 0 0; color:#0F172A;
                        font-size:13px; font-weight:600;">
                +963 991 943 990
              </p>
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td style="padding:24px 40px 32px 40px;
                       border-top:1px solid #F1F5F9; text-align:center;">
              <p style="margin:0; color:#94A3B8; font-size:11px;
                        line-height:18px;">
                هذه رسالة آلية من نظام ACCOUNTING PRO.<br>
                يرجى عدم الرد عليها.
              </p>
              <p style="margin:10px 0 0 0; color:#CBD5E1;
                        font-size:10px;">
                © 2026 ACCOUNTING PRO
              </p>
            </td>
          </tr>

        </table>

      </td>
    </tr>
  </table>

</body>
</html>
"""


# ==========================================================
#  قالب نصي (مهم ضد السبام)
# ==========================================================
def build_email_text(
    full_name: str,
    activation_code: str,
    plan_label: str,
    duration_text: str,
    expires_preview: str,
) -> str:
    first_name = full_name.strip().split()[0] if full_name.strip() else "عزيزي"

    return f"""مرحباً {first_name}،

شكراً لاشتراكك في نظام ACCOUNTING PRO.

معلومات حسابك:
- كود الدخول: {activation_code}
- الاشتراك: {plan_label}
- المدة: {duration_text}
- صالح حتى: {expires_preview}

خطوات الاستخدام:
1. افتح تطبيق ACCOUNTING PRO على جهازك.
2. اختر «لدي كود التفعيل».
3. الصق الكود أعلاه ثم اضغط «تفعيل».

ملاحظة: الكود صالح لمرة واحدة فقط. لا تشاركه مع أحد.

للدعم: +963 991 943 990

---
هذه رسالة آلية من نظام ACCOUNTING PRO. يرجى عدم الرد عليها.
"""


# ==========================================================
#  Resend API (الطريقة المفضّلة)
# ==========================================================
def _send_via_resend(
    to_email: str,
    subject: str,
    html: str,
    text: str,
) -> tuple[bool, str]:
    if not RESEND_API_KEY:
        return False, "no_resend_key"

    payload = {
        "from": RESEND_FROM,
        "to": [to_email],
        "subject": subject,
        "html": html,
        "text": text,
        "headers": {
            "List-Unsubscribe": f"<mailto:{settings.SMTP_USER}?subject=unsubscribe>",
            "X-Entity-Ref-ID": "accpro-2026",
        },
    }

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=data,
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8")
            return True, body
    except urllib.error.HTTPError as e:
        try:
            err = e.read().decode("utf-8")
        except Exception:
            err = ""
        return False, f"HTTP {e.code}: {err}"
    except Exception as e:
        return False, str(e)


# ==========================================================
#  Gmail SMTP (احتياطي)
# ==========================================================
def _send_via_smtp(
    to_email: str,
    subject: str,
    html: str,
    text: str,
) -> tuple[bool, str]:
    if not settings.SMTP_USER or not settings.SMTP_PASSWORD:
        return False, "بيانات SMTP غير مكتملة"

    # multipart/alternative: نص + HTML
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject

    # From بصيغة احترافية
    from_header = formataddr(
        ("Accounting Pro Support", settings.SMTP_USER)
    )
    msg["From"] = from_header
    msg["To"] = to_email
    msg["Reply-To"] = settings.SMTP_USER

    # Headers ضد السبام
    msg["Message-ID"] = make_msgid(domain="gmail.com")
    msg["Date"] = formatdate(localtime=True)
    msg["List-Unsubscribe"] = f"<mailto:{settings.SMTP_USER}?subject=unsubscribe>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg["X-Mailer"] = "ACCOUNTING PRO"
    msg["X-Priority"] = "3"
    msg["Precedence"] = "bulk"

    # ✅ أضف النص أولاً ثم HTML (هذا مهم — Gmail يفضّل هذا الترتيب)
    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    try:
        with smtplib.SMTP_SSL(
            settings.SMTP_HOST, settings.SMTP_PORT, timeout=20
        ) as server:
            server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.send_message(msg)
        return True, "OK"
    except Exception as e:
        return False, f"فشل الإرسال: {e}"


# ==========================================================
#  الدالة الرئيسية
# ==========================================================
def send_activation_email(
    to_email: str,
    full_name: str,
    activation_code: str,
    plan_label: str,
    duration_text: str,
    expires_preview: str,
) -> tuple[bool, str]:
    """
    يرسل الإيميل. يجرّب Resend أولاً (إن مُعد)، ثم SMTP.

    duration_text: نص جاهز مثل "30 يوم" أو "1 ساعة" أو "3 أيام و 12 ساعة"
    """
    first_name = full_name.strip().split()[0] if full_name.strip() else ""

    # ✅ موضوع محسّن (بدون "كود تفعيل" المثير للسبام)
    subject = (
        f"معلومات حسابك في ACCOUNTING PRO"
        + (f" — مرحباً {first_name}" if first_name else "")
    )

    html = build_email_html(
        full_name=full_name,
        activation_code=activation_code,
        plan_label=plan_label,
        duration_text=duration_text,
        expires_preview=expires_preview,
    )

    text = build_email_text(
        full_name=full_name,
        activation_code=activation_code,
        plan_label=plan_label,
        duration_text=duration_text,
        expires_preview=expires_preview,
    )

    # حاول Resend أولاً
    if RESEND_API_KEY:
        ok, msg = _send_via_resend(to_email, subject, html, text)
        if ok:
            return True, "تم الإرسال عبر Resend"

    # احتياطي SMTP
    return _send_via_smtp(to_email, subject, html, text)


# ==========================================================
#  رمز التحقق من الهوية (للدعم الفني)
# ==========================================================
def build_verify_html(full_name: str, code: str) -> str:
    first_name = (full_name or "").strip().split()[0] if (full_name or "").strip() else ""

    return f"""<!DOCTYPE html>
<html dir="rtl" lang="ar">
<head><meta charset="UTF-8"></head>
<body style="margin:0;padding:0;background:#F1F5F9;
             font-family:-apple-system,'Segoe UI',Tahoma,Arial,sans-serif;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"
       style="padding:32px 16px;">
  <tr><td align="center">
    <table role="presentation" width="480" cellpadding="0" cellspacing="0"
           style="background:#FFFFFF;border-radius:14px;overflow:hidden;">
      <tr>
        <td style="background:#0F172A;padding:22px 28px;">
          <div style="color:#FFFFFF;font-size:16px;font-weight:800;">
            ACCOUNTING PRO
          </div>
          <div style="color:#FB923C;font-size:11px;font-weight:700;margin-top:2px;">
            التحقق من الهوية
          </div>
        </td>
      </tr>
      <tr>
        <td style="padding:28px;">
          <p style="margin:0 0 8px;color:#0F172A;font-size:15px;font-weight:800;">
            مرحباً {first_name or 'عزيزي العميل'}،
          </p>
          <p style="margin:0 0 18px;color:#475569;font-size:13px;line-height:1.7;">
            هذا رمز التحقق الخاص بك. أعطه لموظف الدعم فقط للتحقق من هويتك.
          </p>
          <div style="font-size:30px;font-weight:800;letter-spacing:8px;
                      color:#EA580C;text-align:center;padding:16px;
                      background:#FFF7ED;border:1px solid #FDBA74;
                      border-radius:10px;">{code}</div>
          <p style="margin:16px 0 0;color:#64748B;font-size:12px;">
            صالح لمدة 15 دقيقة. لا تشاركه مع أي شخص آخر.
          </p>
        </td>
      </tr>
    </table>
  </td></tr>
</table>
</body>
</html>"""


def build_verify_text(full_name: str, code: str) -> str:
    first_name = (full_name or "").strip().split()[0] if (full_name or "").strip() else ""
    return (
        f"مرحباً {first_name or 'عزيزي العميل'}،\n\n"
        f"رمز التحقق الخاص بك: {code}\n\n"
        "صالح لمدة 15 دقيقة. أعطه لموظف الدعم فقط.\n"
    )


def send_verify_code_email(
    to_email: str,
    full_name: str,
    code: str,
) -> tuple[bool, str]:
    """يرسل رمز تحقق للهوية — ليس كود تفعيل."""
    subject = "Accounting Pro - Verification Code"
    html = build_verify_html(full_name, code)
    text = build_verify_text(full_name, code)

    if RESEND_API_KEY:
        ok, msg = _send_via_resend(to_email, subject, html, text)
        if ok:
            return True, "تم الإرسال عبر Resend"

    return _send_via_smtp(to_email, subject, html, text)