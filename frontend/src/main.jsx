import React, { useCallback, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { api } from './api';
import AttendancePage from './components/AttendancePage';
import AdminDashboard from './components/AdminDashboard';
import Login from './components/Login';
import './style.css';

function AdminApp() {
  const [session, setSession] = useState(null);
  const [checked, setChecked] = useState(false);
  const [loginNotice, setLoginNotice] = useState('');

  useEffect(() => {
    api('/api/admin/me')
      .then(({ data }) => {
        if (data.ok) setSession(data);
      })
      .finally(() => setChecked(true));
  }, []);

  const logout = useCallback(async () => {
    await api('/api/admin/logout', { method: 'POST' }).catch(() => {});
    setLoginNotice('');
    setSession(null);
  }, []);

  const handleExpired = useCallback(() => {
    setLoginNotice('انتهت صلاحية الجلسة. يرجى تسجيل الدخول مرة أخرى.');
    setSession(null);
  }, []);

  if (!checked) {
    return <div className="loading-screen">جارٍ التحقق من الجلسة…</div>;
  }

  return session ? (
    <AdminDashboard
      session={session}
      onLogout={logout}
      onSessionExpired={handleExpired}
    />
  ) : (
    <Login
      notice={loginNotice}
      onLogin={(sess) => {
        setLoginNotice('');
        setSession(sess);
      }}
    />
  );
}

function App() {
  return window.location.pathname.startsWith('/admin') ? (
    <AdminApp />
  ) : (
    <AttendancePage />
  );
}

createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
