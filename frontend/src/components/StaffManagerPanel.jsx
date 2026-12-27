import React, { useEffect, useState } from 'react';
import {
  ClipboardList,
  Edit3,
  PlusCircle,
  ShieldCheck,
  Trash2,
  UserPlus,
} from 'lucide-react';
import { api } from '../api';

export default function StaffManagerPanel({
  people,
  serverDay,
  onChanged,
  onUnauthorized,
}) {
  const [staff, setStaff] = useState([]);
  const [audit, setAudit] = useState([]);
  const [form, setForm] = useState({
    id: '',
    name: '',
    title: '',
    greet: '',
    mac: '',
    pin: '',
  });
  const [editing, setEditing] = useState(false);
  const [manual, setManual] = useState({
    person: '',
    kind: 'arrival',
    day: serverDay || new Date().toLocaleDateString('en-CA'),
    time: '09:00',
    note: '',
  });
  const [feedback, setFeedback] = useState(null);
  const [busy, setBusy] = useState(false);

  const loadAll = async () => {
    const [staffRes, auditRes] = await Promise.all([
      api('/api/admin/staff'),
      api('/api/admin/audit'),
    ]);
    if (staffRes.response.status === 401 || auditRes.response.status === 401) {
      onUnauthorized?.();
      return;
    }
    if (staffRes.data.ok) setStaff(staffRes.data.staff || []);
    if (auditRes.data.ok) setAudit(auditRes.data.audit || []);
  };

  useEffect(() => {
    loadAll();
  }, []);

  useEffect(() => {
    if (serverDay) {
      setManual((prev) => ({ ...prev, day: prev.day || serverDay }));
    }
  }, [serverDay]);

  const handleStaffSubmit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setFeedback(null);
    try {
      const { response, data } = await api('/api/admin/staff', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(form),
      });
      if (response.status === 401) {
        onUnauthorized?.();
        return;
      }
      setFeedback({ type: data.ok ? 'success' : 'error', text: data.message });
      if (data.ok) {
        setForm({ id: '', name: '', title: '', greet: '', mac: '', pin: '' });
        setEditing(false);
        await loadAll();
        onChanged?.();
      }
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteStaff = async (item) => {
    if (!window.confirm(`هل أنت متأكد من حذف "${item.name}" من القائمة النشطة؟`)) {
      return;
    }
    const { response, data } = await api(`/api/admin/staff/${encodeURIComponent(item.id)}`, {
      method: 'DELETE',
    });
    if (response.status === 401) {
      onUnauthorized?.();
      return;
    }
    setFeedback({ type: data.ok ? 'success' : 'error', text: data.message });
    if (data.ok) {
      await loadAll();
      onChanged?.();
    }
  };

  const handleManualSubmit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setFeedback(null);
    try {
      const { response, data } = await api('/api/admin/records/manual', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(manual),
      });
      if (response.status === 401) {
        onUnauthorized?.();
        return;
      }
      setFeedback({ type: data.ok ? 'success' : 'error', text: data.message });
      if (data.ok) {
        setManual((prev) => ({ ...prev, note: '' }));
        await loadAll();
        onChanged?.();
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="manage-grid">
      {feedback && (
        <div className={`notice ${feedback.type} full-span`} role="status">
          {feedback.text}
        </div>
      )}

      <section className="panel">
        <div className="panel-title">
          <h2>
            <UserPlus size={18} /> {editing ? 'تعديل بيانات عضو' : 'إضافة عضو جديد'}
          </h2>
          {editing && (
            <button
              type="button"
              className="ghost"
              onClick={() => {
                setEditing(false);
                setForm({ id: '', name: '', title: '', greet: '', mac: '', pin: '' });
              }}
            >
              إلغاء التعديل
            </button>
          )}
        </div>
        <form className="compact-form" onSubmit={handleStaffSubmit}>
          <div className="form-row">
            <div>
              <label htmlFor="st-id">المعرف (إنجليزي بدون مسافات)</label>
              <input
                id="st-id"
                value={form.id}
                onChange={(e) => setForm({ ...form, id: e.target.value })}
                placeholder="مثال: ahmed_ali"
                dir="ltr"
                disabled={editing}
                required
              />
            </div>
            <div>
              <label htmlFor="st-name">الاسم الكامل</label>
              <input
                id="st-name"
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="د. أحمد علي"
                required
              />
            </div>
          </div>
          <div className="form-row">
            <div>
              <label htmlFor="st-title">الصفة / الوظيفة</label>
              <input
                id="st-title"
                value={form.title}
                onChange={(e) => setForm({ ...form, title: e.target.value })}
                placeholder="أستاذ مساعد"
              />
            </div>
            <div>
              <label htmlFor="st-pin">
                الرقم السري (PIN) {editing ? '(اتركه فارغاً للإبقاء على الحالي)' : ''}
              </label>
              <input
                id="st-pin"
                type="password"
                inputMode="numeric"
                value={form.pin}
                onChange={(e) => setForm({ ...form, pin: e.target.value })}
                placeholder="4 إلى 32 خانة — يُشفّر تلقائياً"
                required={!editing}
              />
            </div>
          </div>
          <div className="form-row">
            <div>
              <label htmlFor="st-mac">عنوان MAC للهاتف (اختياري لمتابعة الراوتر)</label>
              <input
                id="st-mac"
                value={form.mac}
                onChange={(e) => setForm({ ...form, mac: e.target.value })}
                placeholder="AA:BB:CC:DD:EE:FF"
                dir="ltr"
              />
            </div>
            <div>
              <label htmlFor="st-greet">رسالة ترحيب مخصصة (اختياري)</label>
              <input
                id="st-greet"
                value={form.greet}
                onChange={(e) => setForm({ ...form, greet: e.target.value })}
                placeholder="صباح الخير يا دكتور"
              />
            </div>
          </div>
          <button type="submit" className="primary" disabled={busy}>
            {editing ? 'تحديث البيانات' : 'حفظ العضو'}
          </button>
        </form>

        <div className="table-scroll" style={{ marginTop: 18 }}>
          <table>
            <thead>
              <tr>
                <th>المعرف</th>
                <th>الاسم</th>
                <th>الصفة</th>
                <th>MAC</th>
                <th>تشفير PIN</th>
                <th>إجراء</th>
              </tr>
            </thead>
            <tbody>
              {staff.map((item) => (
                <tr key={item.id}>
                  <td dir="ltr">{item.id}</td>
                  <td>
                    <b>{item.name}</b>
                  </td>
                  <td>{item.title || '—'}</td>
                  <td dir="ltr">{item.mac || '—'}</td>
                  <td>
                    <span className={`badge ${item.pin_hashed ? 'badge-green' : 'badge-warn'}`}>
                      {item.pin_hashed ? 'مشفر scrypt' : item.has_pin ? 'نصي قديم' : 'بدون'}
                    </span>
                  </td>
                  <td>
                    <div className="row-actions">
                      <button
                        type="button"
                        className="icon-btn"
                        title="تعديل"
                        onClick={() => {
                          setEditing(true);
                          setForm({
                            id: item.id,
                            name: item.name,
                            title: item.title || '',
                            greet: item.greet || '',
                            mac: item.mac || '',
                            pin: '',
                          });
                        }}
                      >
                        <Edit3 size={14} />
                      </button>
                      <button
                        type="button"
                        className="icon-btn danger"
                        title="حذف"
                        onClick={() => handleDeleteStaff(item)}
                      >
                        <Trash2 size={14} />
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
              {!staff.length && (
                <tr>
                  <td colSpan="6" className="empty">
                    لا يوجد أعضاء مسجلون
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <div className="side-column">
        <section className="panel">
          <div className="panel-title">
            <h2>
              <PlusCircle size={18} /> تسجيل حضور/انصراف يدوي
            </h2>
          </div>
          <form className="compact-form" onSubmit={handleManualSubmit}>
            <div>
              <label htmlFor="man-person">العضو</label>
              <select
                id="man-person"
                value={manual.person}
                onChange={(e) => setManual({ ...manual, person: e.target.value })}
                required
              >
                <option value="">اختر العضو</option>
                {people.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="form-row">
              <div>
                <label htmlFor="man-kind">نوع الحركة</label>
                <select
                  id="man-kind"
                  value={manual.kind}
                  onChange={(e) => setManual({ ...manual, kind: e.target.value })}
                >
                  <option value="arrival">حضور</option>
                  <option value="departure">انصراف</option>
                </select>
              </div>
              <div>
                <label htmlFor="man-time">الوقت</label>
                <input
                  id="man-time"
                  type="time"
                  value={manual.time}
                  onChange={(e) => setManual({ ...manual, time: e.target.value })}
                  required
                />
              </div>
            </div>
            <div>
              <label htmlFor="man-day">التاريخ</label>
              <input
                id="man-day"
                type="date"
                value={manual.day}
                onChange={(e) => setManual({ ...manual, day: e.target.value })}
                required
              />
            </div>
            <div>
              <label htmlFor="man-note">السبب (يُحفظ في سجل التدقيق)</label>
              <input
                id="man-note"
                value={manual.note}
                onChange={(e) => setManual({ ...manual, note: e.target.value })}
                placeholder="مثال: تعطل شبكة الهاتف وقت الوصول"
                required
              />
            </div>
            <button type="submit" className="primary" disabled={busy}>
              اعتماد التسجيل اليدوي
            </button>
          </form>
        </section>

        <section className="panel">
          <div className="panel-title">
            <h2>
              <ClipboardList size={18} /> سجل التدقيق (Audit Log)
            </h2>
            <span>{audit.length} عملية</span>
          </div>
          <div className="activity-list">
            {audit.slice(0, 15).map((item, idx) => (
              <div className="activity" key={`${item.ts}-${idx}`}>
                <ShieldCheck size={16} className="audit-icon" />
                <div>
                  <b>
                    {item.actor} · {item.action}
                  </b>
                  <small>
                    {item.target ? `${item.target} — ` : ''}
                    {item.details || 'تم التنفيذ'}
                  </small>
                </div>
                <time>
                  {item.day} {item.time}
                </time>
              </div>
            ))}
            {!audit.length && <p className="muted">لا توجد عمليات مسجلة بعد.</p>}
          </div>
        </section>
      </div>
    </div>
  );
}
