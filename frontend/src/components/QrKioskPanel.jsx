import React, { useEffect, useState } from 'react';
import QRCode from 'qrcode';
import {
  Check,
  Copy,
  Printer,
  QrCode,
  RefreshCw,
  ShieldAlert,
  Wifi,
} from 'lucide-react';
import { api } from '../api';

export default function QrKioskPanel({ onUnauthorized }) {
  const [qrData, setQrData] = useState(null);
  const [wifiImg, setWifiImg] = useState('');
  const [rotImg, setRotImg] = useState('');
  const [secondsLeft, setSecondsLeft] = useState(0);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState('');

  const fetchQr = async () => {
    try {
      const { response, data } = await api('/api/admin/qr');
      if (response.status === 401) {
        onUnauthorized?.();
        return;
      }
      if (!data.ok) {
        setError(data.message || 'تعذر تحميل بيانات QR');
        return;
      }
      setError('');
      setQrData(data);
      setSecondsLeft(data.rotating_qr?.expires_in || 0);

      if (data.wifi?.enabled && data.wifi?.qr_payload) {
        const wUrl = await QRCode.toDataURL(data.wifi.qr_payload, {
          width: 300,
          margin: 2,
          color: { dark: '#102e56', light: '#ffffff' },
        });
        setWifiImg(wUrl);
      } else {
        setWifiImg('');
      }

      if (data.rotating_qr?.enabled && data.rotating_qr?.scan_url) {
        const rUrl = await QRCode.toDataURL(data.rotating_qr.scan_url, {
          width: 240,
          margin: 2,
          color: { dark: '#102e56', light: '#ffffff' },
        });
        setRotImg(rUrl);
      } else {
        setRotImg('');
      }
    } catch {
      setError('تعذر الاتصال بالخادم لتحديث شاشة QR.');
    }
  };

  useEffect(() => {
    fetchQr();
  }, []);

  useEffect(() => {
    if (!qrData?.rotating_qr?.enabled) return undefined;
    const timer = setInterval(() => {
      setSecondsLeft((prev) => {
        if (prev <= 1) {
          fetchQr();
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [qrData?.rotating_qr?.enabled, qrData?.rotating_qr?.token]);

  const copyPortalUrl = async () => {
    const url = qrData?.wifi?.captive_portal_url;
    if (!url) return;
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Ignore clipboard failures.
    }
  };

  if (error) {
    return (
      <section className="panel qr-panel">
        <div className="notice error">{error}</div>
      </section>
    );
  }

  if (!qrData) {
    return (
      <section className="panel qr-panel">
        <p className="muted">جارٍ تجهيز رمز QR…</p>
      </section>
    );
  }

  const wifi = qrData.wifi || {};
  const rot = qrData.rotating_qr || {};

  return (
    <div className="qr-layout">
      <section className="panel qr-panel">
        <div className="panel-title">
          <h2>
            <Wifi size={18} /> رمز QR للاتصال بشبكة واي فاي الكلية (Captive Portal)
          </h2>
          <span className={`badge ${wifi.enabled ? 'badge-green' : 'badge-warn'}`}>
            {wifi.enabled ? `الشبكة: ${wifi.ssid}` : 'غير مضبوط بعد'}
          </span>
        </div>

        {!wifi.enabled ? (
          <div className="notice info">
            <ShieldAlert size={16} style={{ verticalAlign: 'middle', marginInlineEnd: 6 }} />
            لإظهار رمز QR الذي يتصل تلقائياً بواي فاي الكلية، أضف <code>wifi.ssid</code> و<code>wifi.password</code> في <code>config.json</code> (أو عبر المتغيرات البيئية <code>ATT_WIFI_SSID</code> و<code>ATT_WIFI_PASSWORD</code>).
          </div>
        ) : (
          <div className="qr-stage">
            {wifiImg && (
              <img
                src={wifiImg}
                alt={`رمز QR لشبكة ${wifi.ssid}`}
                className="qr-image"
                width={300}
                height={300}
              />
            )}
            <div className="qr-meta">
              <h3 style={{ margin: 0 }}>امسح الرمز للاتصال بواي فاي الكلية</h3>
              <p className="muted" style={{ margin: 0, textAlign: 'center', maxWidth: 340 }}>
                فور الاتصال بالشبكة <b>{wifi.ssid}</b> يفتح راوتر الكلية بوابة تسجيل الحضور تلقائياً للتحقق داخل نطاق <b>{wifi.radius_m || 150} متر</b>.
              </p>
              <div className="check-pills">
                <span className={`badge ${wifi.require_wifi ? 'badge-green' : 'badge-warn'}`}>
                  {wifi.require_wifi
                    ? `فحص IP الشبكة مفعّل (${wifi.allowed_cidrs_count})`
                    : 'فحص IP الشبكة غير مفعّل'}
                </span>
                <span className={`badge ${wifi.webhook_enabled ? 'badge-green' : 'badge-muted'}`}>
                  {wifi.webhook_enabled
                    ? 'Webhook الراوتر مفعّل'
                    : 'Webhook الراوتر غير مضبوط'}
                </span>
              </div>
              <div className="qr-actions">
                <button type="button" onClick={() => window.print()}>
                  <Printer size={15} /> طباعة ملصق QR
                </button>
                <button type="button" onClick={copyPortalUrl}>
                  {copied ? <Check size={15} /> : <Copy size={15} />}
                  {copied ? 'تم نسخ رابط البوابة' : 'نسخ رابط Captive Portal'}
                </button>
              </div>
            </div>
          </div>
        )}
      </section>

      {rot.enabled && (
        <section className="panel qr-panel">
          <div className="panel-title">
            <h2>
              <QrCode size={18} /> رمز QR الإضافي المتجدد
            </h2>
            <span className={`badge ${rot.required ? 'badge-blue' : 'badge-muted'}`}>
              {rot.required ? 'إلزامي' : 'اختياري'}
            </span>
          </div>
          <div className="qr-stage">
            {rotImg && (
              <img
                src={rotImg}
                alt="رمز QR المتجدد"
                className="qr-image"
                width={220}
                height={220}
              />
            )}
            <div className="qr-meta">
              <div className="qr-countdown">
                يتجدد خلال <strong>{secondsLeft}</strong> ثانية
              </div>
              <code className="qr-code-text" dir="ltr">
                {rot.token}
              </code>
              <button type="button" onClick={fetchQr}>
                <RefreshCw size={15} /> تحديث
              </button>
            </div>
          </div>
        </section>
      )}
    </div>
  );
}
