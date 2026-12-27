import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Clock3,
  LocateFixed,
  LockKeyhole,
  MapPin,
  QrCode,
  Radio,
  RefreshCw,
  Search,
  ShieldCheck,
  Wifi,
  WifiOff,
} from 'lucide-react';
import { api } from '../api';
import {
  ADDRESS,
  DEFAULT_RADIUS_M,
  FACULTY,
  OFFICIAL,
  getOrCreateDeviceId,
  safeGetStorage,
  safeRemoveStorage,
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
    radius_m: DEFAULT_RADIUS_M,
    qr_required: false,
    wifi_ssid: '',
    wifi_required: false,
    on_college_wifi: null,
    heartbeat_interval_seconds: 120,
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
  const [presenceToken, setPresenceToken] = useState(() =>
    safeGetStorage('att_presence_token', '')
  );
  const [presenceState, setPresenceState] = useState(null);
  const [checkingPresence, setCheckingPresence] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);

  const isCaptivePortal = useMemo(() => {
    const params = new URLSearchParams(window.location.search);
    return params.get('portal') === '1';
  }, []);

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

  const sendHeartbeat = useCallback(
    (tokenToUse) => {
      const tok = tokenToUse || presenceToken;
      if (!tok) return;
      setCheckingPresence(true);
      const dispatch = async (coords) => {
        try {
          const { response, data } = await api('/api/presence/heartbeat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              presence_token: tok,
              device_id: getOrCreateDeviceId(),
              lat: coords?.latitude,
              lon: coords?.longitude,
              acc: coords?.accuracy,
            }),
          });
          if (response.status === 401 || data.active === false) {
            safeRemoveStorage('att_presence_token');
            setPresenceToken('');
            setPresenceState(null);
            return;
          }
          if (data.ok) {
            setPresenceState({
              status: data.status,
              in_zone: data.in_zone,
              on_wifi: data.on_wifi,
              dist_m: data.dist_m,
              radius_m: data.radius_m,
              server_time: data.server_time,
              message: data.message,
            });
          }
        } catch {
          setPresenceState((prev) => ({
            ...(prev || {}),
            status: 'wrong_network',
            in_zone: false,
            message: 'تعذر إرسال نبضة التواجد إلى الخادم. تأكد من الاتصال بواي فاي الكلية.',
          }));
        } finally {
          setCheckingPresence(false);
        }
      };

      if (navigator.geolocation) {
        navigator.geolocation.getCurrentPosition(
          (pos) => dispatch(pos.coords),
          () => dispatch(null),
          { enableHighAccuracy: true, timeout: 15000, maximumAge: 10000 }
        );
      } else {
        dispatch(null);
      }
    },
    [presenceToken]
  );

  // Periodic live presence heartbeat while checked in and page is open
  useEffect(() => {
    if (!presenceToken) return undefined;
    const intervalMs = Math.max(30, config.heartbeat_interval_seconds || 120) * 1000;
    const timer = setInterval(() => sendHeartbeat(presenceToken), intervalMs);
    const onVisible = () => {
      if (document.visibilityState === 'visible') {
        sendHeartbeat(presenceToken);
      }
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [presenceToken, config.heartbeat_interval_seconds, sendHeartbeat]);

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
    setMessage({
      type: 'info',
      text: `جارٍ التحقق من شبكة الكلية وتحديد موقعك بدقة داخل نطاق ${config.radius_m || DEFAULT_RADIUS_M} متر…`,
    });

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
              device_id: getOrCreateDeviceId(),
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
            if (data.kind === 'arrival' && data.presence_token) {
              safeSetStorage('att_presence_token', data.presence_token);
              setPresenceToken(data.presence_token);
              setPresenceState({
                status: 'in_zone',
                in_zone: true,
                on_wifi: true,
                dist_m: data.dist_m,
                radius_m: data.radius_m || config.radius_m,
                server_time: data.time,
                message: `متصل داخل نطاق الكلية (${data.dist_m} متر)`,
              });
            } else if (data.kind === 'departure') {
              safeRemoveStorage('att_presence_token');
              setPresenceToken('');
              setPresenceState(null);
            }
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
            يتم التحقق من اتصالك بشبكة واي فاي الكلية وتواجدك داخل النطاق الجغرافي المحدد ({config.radius_m || DEFAULT_RADIUS_M} متر).
          </p>

          {(config.wifi_ssid || config.wifi_required || isCaptivePortal) && (
            <div
              className={`wifi-banner ${
                config.on_college_wifi === false && config.wifi_required
                  ? 'blocked'
                  : 'ok'
              }`}
            >
              {config.on_college_wifi === false && config.wifi_required ? (
                <WifiOff size={18} />
              ) : (
                <Wifi size={18} />
              )}
              <span>
                {config.on_college_wifi === false && config.wifi_required
                  ? `لست متصلاً بشبكة الكلية المعتمدة${config.wifi_ssid ? ` (${config.wifi_ssid})` : ''}. امسح QR الواي فاي للاتصال أولاً.`
                  : config.on_college_wifi === true
                    ? `متصل بشبكة واي فاي الكلية${config.wifi_ssid ? ` (${config.wifi_ssid})` : ''} ✓`
                    : `شبكة الكلية المعتمدة: ${config.wifi_ssid || 'مضبوطة عبر الراوتر'}`}
              </span>
            </div>
          )}

          {(qrToken || config.qr_required) && (
            <div className={`qr-banner ${qrToken ? 'ready' : 'missing'}`}>
              <QrCode size={18} />
              <span>
                {qrToken
                  ? 'تم التقاط رمز QR للجلسة الحالية.'
                  : 'يتطلب مسح رمز QR المتجدد من شاشة الكلية.'}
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
                <label htmlFor="qr-manual">رمز QR</label>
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

          {presenceToken && (
            <div
              className={`presence-card ${
                presenceState?.in_zone === false ? 'alert' : 'active'
              }`}
            >
              <div className="presence-head">
                {presenceState?.in_zone === false ? (
                  <AlertTriangle size={18} />
                ) : (
                  <Radio size={18} />
                )}
                <b>
                  {presenceState?.in_zone === false
                    ? 'تنبيه متابعة النطاق'
                    : 'متابعة التواجد داخل النطاق نشطة'}
                </b>
                <button
                  type="button"
                  className="ghost tiny-btn"
                  disabled={checkingPresence}
                  onClick={() => sendHeartbeat(presenceToken)}
                >
                  <RefreshCw size={13} /> تحديث
                </button>
              </div>
              <p>
                {presenceState?.message ||
                  `يتم التحقق تلقائياً كل ${Math.round((config.heartbeat_interval_seconds || 120) / 60)} دقيقة من بقائك على شبكة الكلية وداخل ${config.radius_m || DEFAULT_RADIUS_M} متر.`}
              </p>
              {presenceState?.server_time && (
                <small>
                  آخر تأكيد: {presenceState.server_time}
                  {presenceState.dist_m != null
                    ? ` · المسافة: ${presenceState.dist_m} / ${presenceState.radius_m || DEFAULT_RADIUS_M} م`
                    : ''}
                </small>
              )}
            </div>
          )}

          <div className="privacy-note">
            <ShieldCheck size={17} />
            <span>
              يُستخدم اتصال واي فاي الكلية وإحداثيات GPS للتحقق من التواجد داخل نطاق {config.radius_m || DEFAULT_RADIUS_M} متر أثناء ساعات الدوام فقط.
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
              <Wifi size={18} />
              <span>
                الاتصال بشبكة واي فاي الكلية يفتح بوابة التسجيل ويتابع التواجد داخل النطاق
              </span>
            </div>
            <div>
              <MapPin size={18} />
              <span>نطاق التحقق الجغرافي المعتمد: {config.radius_m || DEFAULT_RADIUS_M} متر حول مركز الكلية</span>
            </div>
            <div>
              <Clock3 size={18} />
              <span>بداية الدوام المعتمدة: {config.work_start || '09:00'}</span>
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
