# نظام الحضور – كلية التربية النوعية، جامعة أسيوط

نظام إلكتروني لتسجيل ومتابعة الحضور والانصراف بالتحقق الجغرافي (GPS) ورمز QR المتجدد، بواجهة **React + Vite** وخادم **Flask** وتخزين ذري (**SQLite WAL** أو **Upstash Redis**).

## التشغيل السريع للتطوير

1. أنشئ ملف الإعدادات انطلاقاً من [config.example.json](config.example.json):
   ```bash
   cp config.example.json config.json
   ```
2. ثبّت اعتماديات Python وشغّل الخادم:
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements-dev.txt
   .venv/bin/python app.py
   ```
3. لتشغيل واجهة التطوير مع Vite:
   ```bash
   cd frontend
   npm install
   npm run dev
   ```

## بناء نسخة الإنتاج والنشر

```bash
cd frontend
npm install
npm run build
```

ثم شغّل الخادم عبر Gunicorn:
```bash
gunicorn -w 2 -b 0.0.0.0:5000 app:app
```

سيخدم Flask ملفات الواجهة المبنية من `frontend/dist` على `/` و`/admin`.

## متغيرات البيئة المهمة

| المتغير | الوظيفة |
| --- | --- |
| `ATT_CONFIG_JSON` أو `ATT_CONFIG` | إعدادات الكلية والموقع والدوام (`work_start`, `grace_minutes`, `radius_m`) |
| `ATT_PEOPLE_JSON` | قائمة الأعضاء الاختيارية (تُدعم أرقام PIN المشفرة بصيغة `scrypt:...`) |
| `ATT_ADMINS_JSON` | حسابات الإدارة (`role`: `admin` أو `viewer`) |
| `ATT_SESSION_SECRET` | مفتاح توقيع الجلسات (32 حرفاً على الأقل) |
| `ATT_QR_SECRET` | تفعيل رمز QR المتجدد تلقائياً لمنع تزييف GPS (اختياري، يُلزم QR عند ضبطه ما لم يكن `require_qr: false`) |
| `ATT_DB_PATH` | مسار قاعدة بيانات SQLite (الافتراضي `data/attendance.db`) |
| `UPSTASH_REDIS_REST_URL` / `_TOKEN` | استخدام Upstash Redis (قوائم ذرية بدون فقدان بيانات) |
| `ATT_CORS_ORIGINS` | قائمة نطاقات CORS المسموحة (مفصولة بفاصلة، لا تُطبّق على `/api/admin/*`) |
| `ATT_SYNC_EMAIL` | اضبطها `1` في البيئات السحابية Serverless لإرسال الإيميل قبل انتهاء الطلب |
| `ATT_TRUST_PROXY` | اضبطها `1` فقط خلف Reverse Proxy موثوق لقراءة `X-Forwarded-For` |
| `ATT_ALLOW_QUERY_TOKEN` | اضبطها `1` فقط للتوافق مع عملاء قدماء يمررون `?token=` إلى `/api/records` (الأفضل Header `Authorization: Bearer`) |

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
