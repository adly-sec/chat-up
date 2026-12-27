# نظام الحضور والمتابعة الجغرافية – كلية التربية النوعية، جامعة أسيوط

نظام إلكتروني لتسجيل ومتابعة الحضور والانصراف عبر **واي فاي الكلية (Wi-Fi QR + Captive Portal)** والتحقق من **نطاق IP الشبكة + GPS (150 متر)** مع **متابعة مستمرة لعدم الخروج من النطاق** عبر المتصفح (Heartbeat) و**Webhook راوتر الكلية**.

## آلية العمل الكاملة

1. **مسح رمز QR واحد (واي فاي الكلية):** يُعرض من لوحة الإدارة (تبويب `QR الواي فاي`) بصيغة `WIFI:T:WPA;S:...;P:...;;`، فيتصل هاتف العضو بشبكة الكلية تلقائياً.
2. **فتح البوابة تلقائياً (Captive Portal):** راوتر الكلية يوجّه طلبات الفحص (`/generate_204`, `/hotspot-detect.html`, `/connecttest.txt`) إلى صفحة الحضور تلقائياً.
3. **التحقق المزدوج (الشبكة + 150 متر):** يتحقق الخادم من أن الجهاز متصل فعلياً بشبكة الكلية (`wifi.allowed_cidrs`) وموجود داخل نطاق **150 متر** (`radius_m`).
4. **المتابعة المستمرة لعدم الخروج من النطاق:**
   - **من المتصفح (Heartbeat):** يرسل المتصفح نبضات دورية كل دقيقتين تتحقق من استمرار الاتصال بواي فاي الكلية + البقاء داخل 150 متر، وتُصدر تنبيهاً فورياً عند الخروج أو التحوّل لبيانات الهاتف.
   - **من راوتر الكلية (Router Webhook):** حتى لو أقفل الموظف شاشة الهاتف، يرسل الراوتر (MikroTik / UniFi / OpenWrt) إشعاراً فورياً إلى `POST /api/network/webhook` عند انفصال الجهاز عن الواي فاي لتسجيل تنبيه وإشعار المشرف.

---

## التشغيل السريع

```bash
cp config.example.json config.json
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
cd frontend && npm install && npm run build && cd ..
.venv/bin/gunicorn -w 2 -b 0.0.0.0:5000 app:app
```

---

## إعداد متغيرات البيئة المهمة

| المتغير | الوظيفة |
| --- | --- |
| `ATT_WIFI_SSID` / `ATT_WIFI_PASSWORD` | اسم وكلمة مرور شبكة واي فاي الكلية لتوليد رمز QR (تُخزّن في البيئة أو `config.json` فقط) |
| `ATT_WIFI_SECURITY` | نوع التشفير (`WPA` افتراضياً أو `NOPASS`) |
| `ATT_WIFI_ALLOWED_CIDRS` | نطاقات IP المسموحة لشبكة الكلية مفصولة بفاصلة مثل `192.168.10.0/24,41.33.x.x/32` |
| `ATT_REQUIRE_WIFI` | إلزام الاتصال بشبكة الكلية (يُفعّل تلقائياً عند ضبط `allowed_cidrs`) |
| `ATT_NETWORK_WEBHOOK_SECRET` | مفتاح سري (16+ حرفاً) لمصادقة إشعارات راوتر الكلية على `/api/network/webhook` |
| `ATT_CONFIG_JSON` أو `ATT_CONFIG` | إعدادات الكلية والموقع (`radius_m: 150`, `work_start`, `grace_minutes`) |
| `ATT_ADMINS_JSON` / `ATT_SESSION_SECRET` | حسابات الإدارة ومفتاح توقيع الجلسات (32+ حرفاً) |
| `ATT_TRUST_PROXY` | اضبطها `1` خلف Reverse Proxy لقراءة `X-Forwarded-For` |

---

## تشغيل نقطة الاتصال من كيسة الكمبيوتر (PC + USB Wi-Fi Adapter)

بما أن الكلية تعمل بالإيثرنت فقط وتوجد كيسة مخصصة عليها USB Wi-Fi Adapter لفتح نقطة الاتصال، يوفّر المشروع سكريبت المراقبة الجاهز [`scripts/hotspot_watcher.py`](scripts/hotspot_watcher.py) بدون أي مكتبات خارجية لمتابعة الأجهزة المتصلة (IP + MAC) وإرسال أحداث الاتصال والانفصال إلى `/api/network/webhook` تلقائياً:

### على Windows (Mobile Hotspot)
```powershell
python scripts/hotspot_watcher.py `
  --url https://attendance.your-college.edu.eg/api/network/webhook `
  --secret YOUR_32_CHAR_WEBHOOK_SECRET `
  --subnet 192.168.137.0/24
```

### على Linux / Ubuntu (`hostapd` أو `nmcli` Hotspot)
```bash
python3 scripts/hotspot_watcher.py \
  --url https://attendance.your-college.edu.eg/api/network/webhook \
  --secret YOUR_32_CHAR_WEBHOOK_SECRET \
  --iface wlan0 --subnet 10.42.0.0/24
```

### ملاحظات هندسية مهمة جداً لوضع الكيسة + الأدابتور
1. **حد الأجهزة في Windows Hotspot:** نقطة الاتصال المدمجة في Windows 10/11 تسمح بحد أقصى **8 أجهزة متصلة في نفس اللحظة**. إذا كان عدد الحاضرين المتزامنين أكبر، يُنصح بتشغيل **Ubuntu Linux (`hostapd` + `dnsmasq`)** على نفس الكيسة (يدعم 30–60+ جهازاً + Captive Portal كامل) أو توصيل **Access Point** بسيط بكابل الإيثرنت.
2. **مدى الإشارة:** USB Wi-Fi Adapter عادي يغطي عادةً **15–40 متراً** داخل المباني؛ لتغطية تصل إلى **100–150 متراً** يلزم أدابتور بأنتينا خارجية عالية الكسب (High-Gain) أو Access Point.
3. **شرط HTTPS للـ GPS:** متصفحات الموبايل تمنع `navigator.geolocation` على روابط `http://` المحلية؛ لذا شغّل الموقع عبر **HTTPS** (سحابي أو عبر Cloudflare Tunnel مجاني من الكيسة نفسها).
4. **قيمة `allowed_cidrs`:** لو الخادم سحابي ضع فيها الـ Public IP الثابت لإنترنت الكلية؛ ولو الخادم محلي على الكيسة ضع `192.168.137.0/24` (Windows) أو `10.42.0.0/24` (Linux).

---

## ربط راوتر خارجي (اختياري — MikroTik / OpenWrt / UniFi)

### مثال إرسال إشعار من راوتر MikroTik / OpenWrt / سكريبت مراقبة

عند اتصال أو انفصال جهاز على شبكة الكلية، أرسل طلب `POST`:

```bash
curl -X POST https://attendance.your-college.edu.eg/api/network/webhook \
  -H "Content-Type: application/json" \
  -H "X-Network-Secret: YOUR_32_CHAR_WEBHOOK_SECRET" \
  -d '{"event":"disconnected","ip":"192.168.10.42","mac":"AA:BB:CC:DD:EE:FF"}'
```

القيم المدعومة لحقل `event`:
- `"connected"` أو `"seen"`: يحدّث ارتباط `IP ↔ MAC` ويؤكد بقاء الجهاز داخل الشبكة.
- `"disconnected"`: يُسجّل مخالفة انفصال عن الشبكة في لوحة الإدارة ويرسل إشعاراً للمشرف.
- يدعم أيضاً إرسال دفعة أحداث في طلب واحد: `{"events": [{...}, {...}]}`.

### إعداد Captive Portal على MikroTik Hotspot (ملخص)
- أضف نطاق خادم الحضور إلى `Walled Garden` حتى يعمل قبل فتح الإنترنت العام.
- وجّه صفحة تسجيل الدخول (أو `hotspot/login.html`) لإعادة التوجيه تلقائياً إلى `https://attendance.your-college.edu.eg/?portal=1`.
- المسارات القياسية `/generate_204` و`/hotspot-detect.html` و`/connecttest.txt` و`/ncsi.txt` مهيأة جاهزة لإعادة التوجيه التلقائي إلى `/?portal=1`.

---

## توليد كلمات مرور وPINs مشفرة

```bash
python3 scripts/hash_credentials.py pin 1234
python3 scripts/hash_credentials.py admin dean "StrongPassword!" --name "عميد الكلية" --role admin
python3 scripts/hash_credentials.py secret
```

## تشغيل الاختبارات التلقائية

```bash
.venv/bin/pytest -v
```
