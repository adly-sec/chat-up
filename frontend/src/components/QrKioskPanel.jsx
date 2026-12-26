import React, { useEffect, useState } from 'react';
import QRCode from 'qrcode';
import { Copy, Check, QrCode, RefreshCw, ShieldAlert } from 'lucide-react';
import { api } from '../api';

export default function QrKioskPanel({ onUnauthorized }) {
  const [qrData, setQrData] = useState(null);
  const [imgUrl, setImgUrl] = useState('');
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
        setError(data.message || 'تعذر تحميل رمز QR');
        return;
      }
      setError('');
      setQrData(data);
      setSecondsLeft(data.expires_in || 0);
      if (data.enabled && data.scan_url) {
        const url = await QRCode.toDataURL(data.scan_url, {
          width: 280,
          margin: 2,
          color: { dark: '#102e56', light: '#ffffff' },
        });
        setImgUrl(url);
      }
    } catch {
      setError('تعذر الاتصال بالخادم لتحديث رمز QR.');
    }
  };

  useEffect(() => {
    fetchQr();
  }, []);

  useEffect(() => {
    if (!qrData?.enabled) return undefined;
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
  }, [qrData?.enabled, qrData?.token]);

  const copyLink = async () => {
    if (!qrData?.scan_url) return;
    try {
      await navigator.clipboard.writeText(qrData.scan_url);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Ignore clipboard failures in restricted contexts.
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

  if (!qrData.enabled) {
    return (
      <section className="panel qr-panel">
        <div className="panel-title">
          <h2>
            <ShieldAlert size={18} /> رمز QR الديناميكي غير مفعّل
          </h2>
        </div>
        <p className="muted">
          لمنع تزييف إحداثيات GPS من خارج الكلية، اضبط المتغير البيئي <code>ATT_QR_SECRET</code> (نص عشوائي قوي لا يقل عن 24 حرفاً) ثم أعد تشغيل الخادم لتفعيل رمز QR متجدد تلقائياً يمكن عرضه على شاشة عند المدخل.
        </p>
      </section>
    );
  }

  return (
    <section className="panel qr-panel">
      <div className="panel-title">
        <h2>
          <QrCode size={18} /> شاشة رمز QR المتجدد
        </h2>
        <span className={`badge ${qrData.required ? 'badge-blue' : 'badge-muted'}`}>
          {qrData.required ? 'إلزامي عند التسجيل' : 'اختياري'}
        </span>
      </div>
      <div className="qr-stage">
        {imgUrl && (
          <img
            src={imgUrl}
            alt="رمز QR لتسجيل الحضور"
            className="qr-image"
            width={280}
            height={280}
          />
        )}
        <div className="qr-meta">
          <div className="qr-countdown">
            يتجدد الرمز تلقائياً خلال <strong>{secondsLeft}</strong> ثانية
          </div>
          <code className="qr-code-text" dir="ltr">
            {qrData.token}
          </code>
          <div className="qr-actions">
            <button type="button" onClick={fetchQr}>
              <RefreshCw size={15} /> تحديث الآن
            </button>
            <button type="button" onClick={copyLink}>
              {copied ? <Check size={15} /> : <Copy size={15} />}
              {copied ? 'تم النسخ' : 'نسخ رابط المسح'}
            </button>
          </div>
        </div>
      </div>
    </section>
  );
}
