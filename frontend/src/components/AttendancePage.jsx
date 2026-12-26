import React, { useEffect, useMemo, useState } from 'react';
import {
  Clock3,
  LocateFixed,
  LockKeyhole,
  MapPin,
  QrCode,
  Search,
  ShieldCheck,
} from 'lucide-react';
import { api } from '../api';
import {
  ADDRESS,
  FACULTY,
  OFFICIAL,
  safeGetStorage,
  safeSetStorage,
} from '../constants';
import FacultyHeader from './FacultyHeader';
import MapPanel from './MapPanel';

function geolocationErrorMessage(err) {
  if (!err) return 'تعذر تحديد موقعك. فعّل خدمة الموقع واسمح للمتصفح باستخدامها.';
  switch (err.code) {
    case 1:
      return 'تم رفض إذن الموقع الجغرافي. يرجى السماح للمتصفح بالوصول إلى الموقع من الإعدادات.';
    case 2:
      return 'تعذر التقاط إشارة GPS حالياً. تأكد من تفعيل خدمة الموقع والوقوف في مكان مفتوح.';
    case 3:
      return 'انتهت مهلة تحديد الموقع. تأكد من قوة إشارة GPS وحاول مرة أخرى.';
    default:
      return 'تعذر تحديد موقعك. فعّل خدمة الموقع واسمح للمتصفح باستخدامها.';
  }
}

export default function AttendancePage() {
  const [config, setConfig] = useState({
    people: [],
    radius_m: 200,
    qr_required: false,
    college_ar: FACULTY,
    address_ar: ADDRESS,
    official_url: OFFICIAL,
  });
  const [person, setPerson] = useState(() => safeGetStorage('att_person', ''));
  const [search, setSearch] = useState('');
  const [pin, setPin] = useState('');
  const [qrToken, setQrToken] = useState(() => {
    const params = new URLSearchParams(window.location.search);
    return params.get('qr') || '';
  });
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);

  useEffect(() => {
    api('/api/public-config')
      .then(({ data }) => {
        if (data.ok) {
          setConfig((prev) => ({ ...prev, ...data }));
        }
      })
      .catch(() => {
        setMessage({
          type: 'error',
          text: 'تعذر تحميل قائمة الأسماء. حاول تحديث الصفحة.',
        });
      });
  }, []);

  const filteredPeople = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return config.people;
    return config.people.filter(
      (p) =>
        p.name.toLowerCase().includes(q) ||
        (p.title && p.title.toLowerCase().includes(q)) ||
        p.id === person
    );
  }, [config.people, search, person]);

  const handleScan = (e) => {
    e.preventDefault();
    if (busy) return;
    if (!person) {
      setMessage({ type: 'error', text: 'اختر اسمك أولاً.' });
      return;
    }
    if (config.qr_required && !qrToken.trim()) {
      setMessage({
        type: 'error',
        text: 'يلزم مسح رمز QR الموجود على شاشة الكلية قبل التسجيل.',
      });
      return;
    }
    if (!navigator.geolocation) {
      setMessage({ type: 'error', text: 'المتصفح لا يدعم تحديد الموقع.' });
      return;
    }

    setBusy(true);
    setMessage({ type: 'info', text: 'جارٍ تحديد موقعك بدقة عبر GPS…' });

    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        try {
          const { data } = await api('/api/scan', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              person,
              pin,
              qr: qrToken.trim() || undefined,
              lat: pos.coords.latitude,
              lon: pos.coords.longitude,
              acc: pos.coords.accuracy,
            }),
          });
          setMessage({
            type: data.ok ? 'success' : 'error',
            text: data.message || 'تم تنفيذ الطلب.',
          });
          if (data.ok) {
            safeSetStorage('att_person', person);
            setPin('');
          }
        } catch {
          setMessage({
            type: 'error',
            text: 'تعذر الاتصال بالخادم. حاول مرة أخرى.',
          });
        } finally {
          setBusy(false);
        }
      },
      (err) => {
        setBusy(false);
        setMessage({ type: 'error', text: geolocationErrorMessage(err) });
      },
      { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 }
    );
  };

  return (
    <div className="page-shell">
      <FacultyHeader title={config.college_ar} officialUrl={config.official_url} />
      <main className="attendance-layout">
        <section className="scan-card">
          <div className="card-icon">
            <LocateFixed size={25} />
          </div>
          <p className="eyebrow">بوابة أعضاء هيئة التدريس والعاملين</p>
          <h1>تسجيل الحضور والانصراف</h1>
          <p className="muted">
            يتم التحقق من وجودك داخل النطاق الجغرافي للكلية قبل اعتماد التسجيل.
          </p>

          {(qrToken || config.qr_required) && (
            <div className={`qr-banner ${qrToken ? 'ready' : 'missing'}`}>
              <QrCode size={18} />
              <span>
                {qrToken
                  ? 'تم التقاط رمز QR للجلسة الحالية.'
                  : 'هذا النظام يتطلب مسح رمز QR المتجدد من شاشة الكلية.'}
              </span>
            </div>
          )}

          <form onSubmit={handleScan} noValidate>
            {config.people.length > 8 && (
              <>
                <label htmlFor="person-search">بحث سريع بالاسم</label>
                <div className="input-wrap">
                  <Search size={17} />
                  <input
                    id="person-search"
                    type="search"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="اكتب جزءاً من الاسم للتصفية…"
                  />
                </div>
              </>
            )}

            <label htmlFor="person">الاسم</label>
            <select
              id="person"
              value={person}
              onChange={(e) => setPerson(e.target.value)}
              required
            >
              <option value="">اختر اسمك</option>
              {filteredPeople.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                  {p.title ? ` — ${p.title}` : ''}
                </option>
              ))}
            </select>

            <label htmlFor="pin">الرقم السري (PIN)</label>
            <div className="input-wrap">
              <LockKeyhole size={17} />
              <input
                id="pin"
                type="password"
                inputMode="numeric"
                autoComplete="off"
                value={pin}
                onChange={(e) => setPin(e.target.value)}
                placeholder="أدخل الرقم السري"
              />
            </div>

            {config.qr_required && !qrToken && (
              <>
                <label htmlFor="qr-manual">رمز QR (اختياري للإدخال اليدوي)</label>
                <div className="input-wrap">
                  <QrCode size={17} />
                  <input
                    id="qr-manual"
                    type="text"
                    value={qrToken}
                    onChange={(e) => setQrToken(e.target.value)}
                    placeholder="امسح الرمز أو أدخله هنا"
                    dir="ltr"
                  />
                </div>
              </>
            )}

            <button type="submit" className="primary full" disabled={busy}>
              {busy ? (
                <>
                  <span className="spinner" aria-hidden="true" /> جارٍ التحقق…
                </>
              ) : (
                'تسجيل الآن'
              )}
            </button>
          </form>

          {message && (
            <div
              className={`notice ${message.type}`}
              role="status"
              aria-live="polite"
            >
              {message.text}
            </div>
          )}

          <div className="privacy-note">
            <ShieldCheck size={17} />
            <span>
              يُستخدم موقع GPS للتحقق من نطاق الكلية وقت التسجيل فقط ولا يتم تتبعك لاحقاً.
            </span>
          </div>
        </section>

        <div className="side-column">
          <MapPanel
            radius={config.radius_m}
            title={config.college_ar}
            address={config.address_ar}
          />
          <div className="info-strip">
            <div>
              <Clock3 size={18} />
              <span>التسجيل متاح وفق إعدادات الدوام المعتمدة ({config.work_start || '09:00'})</span>
            </div>
            <div>
              <MapPin size={18} />
              <span>يشترط السماح بالوصول للموقع الجغرافي بدقة عالية</span>
            </div>
          </div>
        </div>
      </main>
      <footer>
        © {new Date().getFullYear()} {config.college_ar}
      </footer>
    </div>
  );
}
