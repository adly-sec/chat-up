import React, { useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import { api } from '../api';
import FacultyHeader from './FacultyHeader';

export default function Login({ onLogin, notice = '' }) {
  const [user, setUser] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState(notice);
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      const { data } = await api('/api/admin/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user, password }),
      });
      if (data.ok) {
        onLogin(data);
      } else {
        setError(data.message || 'تعذر تسجيل الدخول');
      }
    } catch {
      setError('تعذر الاتصال بالخادم');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-page">
      <div className="login-box">
        <FacultyHeader compact />
        <div className="login-content">
          <div className="card-icon">
            <ShieldCheck size={24} />
          </div>
          <h1>دخول الإدارة</h1>
          <p className="muted">سجّل الدخول لمتابعة سجلات الحضور والتقارير.</p>
          <form onSubmit={submit}>
            <label htmlFor="admin-user">اسم المستخدم</label>
            <input
              id="admin-user"
              value={user}
              onChange={(e) => setUser(e.target.value)}
              autoComplete="username"
              required
            />
            <label htmlFor="admin-pass">كلمة المرور</label>
            <input
              id="admin-pass"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              required
            />
            <button type="submit" className="primary full" disabled={busy}>
              {busy ? (
                <>
                  <span className="spinner" aria-hidden="true" /> جارٍ الدخول…
                </>
              ) : (
                'تسجيل الدخول'
              )}
            </button>
          </form>
          {error && (
            <div className="notice error" role="alert">
              {error}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
