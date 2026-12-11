import urllib.request
import json
import os

# جلب الإعدادات من متغيرات البيئة
OPENWA_URL = "http://localhost:2785"
OPENWA_SESSION_ID = "cba26c9c-9466-4ec9-88ca-3d3c235cf1a1"
OPENWA_API_KEY = "owa_k1_e20d0676c9e13e4010935ba1f9526be8bccfd0c1e440f30a6b019be220edc681"

def send_whatsapp_message(phone: str, message: str) -> tuple[bool, str]:
    if not phone:
        return False, "رقم الهاتف فارغ"

    # تنظيف الرقم وإضافة @c.us
    formatted_phone = phone.replace("+", "").replace(" ", "").strip() + "@c.us"
    
    url = f"{OPENWA_URL}/api/sessions/{OPENWA_SESSION_ID}/messages/send-text"
    
    payload = {
        "chatId": formatted_phone,
        "text": message
    }
    
    data = json.dumps(payload).encode("utf-8")
    
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-API-Key": OPENWA_API_KEY
        },
        method="POST"
    )
    
    try:
        with urllib.request.urlopen(req, timeout=300) as response:
            return True, "تم الإرسال بنجاح"
    except urllib.error.HTTPError as e:
        error_msg = e.read().decode("utf-8")
        return False, f"فشل الإرسال: {error_msg}"
    except Exception as e:
        return False, f"خطأ في الاتصال: {str(e)}"