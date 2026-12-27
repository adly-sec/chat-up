import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  CalendarDays,
  CheckCircle2,
  Clock3,
  Download,
  ListChecks,
  LogOut,
  Printer,
  QrCode,
  RefreshCw,
  Search,
  Settings2,
  Users,
  Wifi,
  XCircle,
} from 'lucide-react';
import { api, downloadCsv } from '../api';
import {
  alertTypeLabel,
  DEFAULT_RADIUS_M,
  FACULTY,
  formatDuration,
  methodLabel,
  zoneStatusMeta,
} from '../constants';
import FacultyHeader from './FacultyHeader';
import MapPanel from './MapPanel';
import QrKioskPanel from './QrKioskPanel';
import StaffManagerPanel from './StaffManagerPanel';

export default function AdminDashboard({ session, onLogout, onSessionExpired }) {
  const [data, setData] = useState({
    people: [],
    records: [],
    summary: [],
    alerts: [],
    wifi: {},
    radius_m: DEFAULT_RADIUS_M,
    work_start: '09:00',
    grace_minutes: 15,
    server_day: '',
  });
  const [connState, setConnState] = useState({ ok: true, label: 'جارٍ التحميل…' });
  const [day, setDay] = useState('');
  const [tab, setTab] = useState('today');
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('all');
  const initializedDay = useRef(false);

  const load = useCallback(async () => {
    setConnState((prev) => ({ ...prev, label: 'جارٍ التحديث…' }));
    const queryDay = tab === 'all' ? 'all' : day;
    const url = queryDay
      ? `/api/admin/data?day=${encodeURIComponent(queryDay)}`
      : '/api/admin/data';
    try {
      const { response, data: d } = await api(url);
      if (response.status === 401) {
        onSessionExpired?.();
        return;
      }
      if (d.ok) {
        setData(d);
        if (!initializedDay.current && d.server_day) {
          initializedDay.current = true;
          setDay(d.server_day);
        }
        setConnState({ ok: true, label: 'متصل' });
      } else {
        setConnState({ ok: false, label: d.message || 'تعذر التحديث' });
      }
    } catch {
      setConnState({ ok: false, label: 'تعذر الاتصال' });
    }
  }, [day, tab, onSessionExpired]);

  useEffect(() => {
    if (tab === 'today' || tab === 'all') {
      load();
      const timer = setInterval(load, 30000);
      return () => clearInterval(timer);
    }
    return undefined;
  }, [load, tab]);

  const summary = data.summary || [];
  const alerts = data.alerts || [];

  const stats = useMemo(() => {
    const inside = summary.filter((x) => x.status === 'present').length;
    const left = summary.filter((x) => x.status === 'departed').length;
    const absent = summary.filter((x) => x.status === 'absent').length;
    const late = summary.filter((x) => x.late_minutes > 0).length;
    const zoneAlerts = summary.filter(
      (x) => x.live_zone && zoneStatusMeta(x.live_zone.status).alert
    ).length;
    return {
      total: data.people?.length || 0,
      inside,
      left,
      absent,
      late,
      zoneAlerts,
    };
  }, [summary, data.people]);

  const filteredSummary = useMemo(() => {
    const q = search.trim().toLowerCase();
    return summary.filter((row) => {
      if (statusFilter !== 'all') {
        if (statusFilter === 'late' && !(row.late_minutes > 0)) return false;
        if (
          statusFilter === 'alerts' &&
          !(row.live_zone && zoneStatusMeta(row.live_zone.status).alert)
        ) {
          return false;
        }
        if (
          statusFilter !== 'late' &&
          statusFilter !== 'alerts' &&
          row.status !== statusFilter
        ) {
          return false;
        }
      }
      if (!q) return true;
      return (
        row.name.toLowerCase().includes(q) ||
        (row.title && row.title.toLowerCase().includes(q))
      );
    });
  }, [summary, search, statusFilter]);

  const filteredRecords = useMemo(() => {
    const q = search.trim().toLowerCase();
    return [...(data.records || [])]
      .sort((a, b) => b.ts - a.ts)
      .filter((r) => {
        if (statusFilter === 'arrival' && r.kind !== 'arrival') return false;
        if (statusFilter === 'departure' && r.kind !== 'departure') return false;
        if (!q) return true;
        return (
          (r.name && r.name.toLowerCase().includes(q)) ||
          (r.day && r.day.includes(q)) ||
          (r.note && r.note.toLowerCase().includes(q))
        );
      });
  }, [data.records, search, statusFilter]);

  const exportCsv = () => {
    if (tab === 'today' && summary.length) {
      const lines = [
        [
          'التاريخ',
          'الاسم',
          'الصفة',
          'الحالة',
          'حالة النطاق المباشر',
          'أول حضور',
          'آخر انصراف',
          'مدة العمل (دقيقة)',
          'التأخير (دقيقة)',
          'المسافة (م)',
          'مخالفات النطاق',
          'الإشعار',
        ],
      ];
      filteredSummary.forEach((row) => {
        const statusAr =
          row.status === 'present'
            ? 'حاضر'
            : row.status === 'departed'
              ? 'انصرف'
              : 'لم يسجل';
        const zoneLabel = row.live_zone
          ? zoneStatusMeta(row.live_zone.status).label
          : '';
        lines.push([
          day || data.server_day,
          row.name,
          row.title || '',
          statusAr,
          zoneLabel,
          row.first_arrival || '',
          row.last_departure || '',
          row.work_minutes,
          row.late_minutes,
          row.dist_m ?? '',
          row.live_zone?.violation_count ?? 0,
          row.emailed === null ? '' : row.emailed ? 'تم' : 'لم يتم',
        ]);
      });
      downloadCsv(`attendance-summary-${day || data.server_day}.csv`, lines);
      return;
    }

    const lines = [
      [
        'التاريخ',
        'الاسم',
        'الحركة',
        'الوقت',
        'المسافة (م)',
        'دقة GPS (م)',
        'الطريقة',
        'البريد',
        'ملاحظة',
      ],
    ];
    filteredRecords.forEach((r) => {
      lines.push([
        r.day,
        r.name,
        r.kind === 'arrival' ? 'حضور' : 'انصراف',
        r.time,
        r.dist_m ?? '',
        r.acc_m ?? '',
        methodLabel(r.method),
        r.emailed ? 'تم' : 'لم يتم',
        r.note || '',
      ]);
    });
    const suffix = tab === 'all' ? 'all' : day || data.server_day || 'records';
    downloadCsv(`attendance-${suffix}.csv`, lines);
  };

  return (
    <div className="admin-shell">
      <header className="admin-header">
        <FacultyHeader compact />
        <div className="header-actions">
          <span className={`connection ${connState.ok ? 'online' : 'offline'}`}>
            <i /> {connState.label}
          </span>
          {data.wifi?.ssid && (
            <span className="user-pill">
              <Wifi size={12} style={{ verticalAlign: 'middle', marginInlineEnd: 4 }} />
              {data.wifi.ssid} · {data.radius_m || DEFAULT_RADIUS_M} م
            </span>
          )}
          <span className="user-pill">
            {session.name} · {session.role === 'admin' ? 'مسؤول' : 'عرض فقط'}
          </span>
          <button type="button" className="ghost" onClick={load}>
            <RefreshCw size={16} /> تحديث
          </button>
          <button type="button" className="ghost" onClick={onLogout}>
            <LogOut size={16} /> خروج
          </button>
        </div>
      </header>

      <main className="admin-main">
        <div className="toolbar">
          <div>
            <h1>لوحة متابعة الحضور والنطاق</h1>
            <p className="muted">
              {tab === 'all'
                ? 'سجل كافة الحركات التاريخية'
                : tab === 'qr'
                  ? 'رمز QR للاتصال بواي فاي الكلية وبوابة Captive Portal'
                  : tab === 'manage'
                    ? 'إدارة الأعضاء (وربط عناوين MAC) والتسجيل اليدوي وسجل التدقيق'
                    : `ملخص يوم ${day || data.server_day || '…'} · نطاق ${data.radius_m || DEFAULT_RADIUS_M} متر · بداية الدوام ${data.work_start || '09:00'}`}
            </p>
          </div>
          <div className="toolbar-controls">
            <button
              type="button"
              className={tab === 'today' ? 'tab active' : 'tab'}
              onClick={() => {
                setTab('today');
                setStatusFilter('all');
              }}
            >
              <CalendarDays size={15} /> سجل اليوم
            </button>
            <button
              type="button"
              className={tab === 'all' ? 'tab active' : 'tab'}
              onClick={() => {
                setTab('all');
                setStatusFilter('all');
              }}
            >
              <ListChecks size={15} /> كل السجلات
            </button>
            <button
              type="button"
              className={tab === 'qr' ? 'tab active' : 'tab'}
              onClick={() => setTab('qr')}
            >
              <QrCode size={15} /> QR الواي فاي
            </button>
            {session.role === 'admin' && (
              <button
                type="button"
                className={tab === 'manage' ? 'tab active' : 'tab'}
                onClick={() => setTab('manage')}
              >
                <Settings2 size={15} /> الإدارة
              </button>
            )}
            {tab === 'today' && (
              <input
                type="date"
                aria-label="اختيار التاريخ"
                value={day}
                onChange={(e) => setDay(e.target.value)}
              />
            )}
            {(tab === 'today' || tab === 'all') && (
              <>
                <button type="button" onClick={exportCsv}>
                  <Download size={16} /> تصدير CSV
                </button>
                <button type="button" onClick={() => window.print()}>
                  <Printer size={16} /> طباعة
                </button>
              </>
            )}
          </div>
        </div>

        {tab === 'today' && (
          <>
            <div className="stats-grid six-cols">
              <Stat icon={<Users />} label="إجمالي الأسماء" value={stats.total} />
              <Stat icon={<CheckCircle2 />} label="حاضر حالياً" value={stats.inside} />
              <Stat icon={<LogOut />} label="انصرف" value={stats.left} />
              <Stat icon={<XCircle />} label="لم يسجل" value={stats.absent} />
              <Stat icon={<Clock3 />} label="متأخر اليوم" value={stats.late} />
              <Stat
                icon={<AlertTriangle />}
                label="تنبيهات النطاق"
                value={stats.zoneAlerts}
                danger={stats.zoneAlerts > 0}
              />
            </div>

            <div className="dashboard-grid">
              <section className="panel">
                <div className="panel-title">
                  <h2>
                    <CalendarDays size={18} /> سجل اليوم ({day || data.server_day})
                  </h2>
                  <span>{data.records?.length || 0} حركة</span>
                </div>

                <div className="filter-bar">
                  <div className="input-wrap compact-input">
                    <Search size={15} />
                    <input
                      type="search"
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                      placeholder="بحث بالاسم أو الصفة…"
                    />
                  </div>
                  <select
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value)}
                    aria-label="تصفية حسب الحالة"
                  >
                    <option value="all">كل الحالات</option>
                    <option value="present">حاضر حالياً</option>
                    <option value="alerts">خارج النطاق / منفصل</option>
                    <option value="departed">انصرف</option>
                    <option value="absent">لم يسجل</option>
                    <option value="late">متأخر</option>
                  </select>
                </div>

                <div className="table-scroll">
                  <table>
                    <thead>
                      <tr>
                        <th>الاسم</th>
                        <th>الحالة</th>
                        <th>متابعة النطاق</th>
                        <th>أول حضور</th>
                        <th>آخر انصراف</th>
                        <th>مدة العمل</th>
                        <th>التأخير</th>
                        <th>المسافة</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredSummary.map((row) => {
                        const zoneMeta = row.live_zone
                          ? zoneStatusMeta(row.live_zone.status)
                          : null;
                        return (
                          <tr key={row.id}>
                            <td>
                              <b>{row.name}</b>
                              {row.has_manual && (
                                <span
                                  className="badge badge-warn"
                                  style={{ marginInlineStart: 6 }}
                                >
                                  يدوي
                                </span>
                              )}
                            </td>
                            <td>
                              <span className={`status-tag ${row.status}`}>
                                {row.status === 'present'
                                  ? 'حاضر'
                                  : row.status === 'departed'
                                    ? 'انصرف'
                                    : 'لم يسجل'}
                              </span>
                            </td>
                            <td>
                              {zoneMeta ? (
                                <div className="zone-cell">
                                  <span className={`badge ${zoneMeta.cls}`}>
                                    {zoneMeta.label}
                                  </span>
                                  {row.live_zone.last_seen_time && (
                                    <small className="zone-sub">
                                      {row.live_zone.last_seen_time} ·{' '}
                                      {row.live_zone.source === 'router'
                                        ? 'راوتر'
                                        : row.live_zone.source === 'heartbeat'
                                          ? 'نبضة'
                                          : 'مسح'}
                                    </small>
                                  )}
                                </div>
                              ) : (
                                '—'
                              )}
                            </td>
                            <td>{row.first_arrival || '—'}</td>
                            <td>{row.last_departure || '—'}</td>
                            <td>{formatDuration(row.work_minutes)}</td>
                            <td>
                              {row.late_minutes > 0 ? (
                                <span className="badge badge-red">
                                  +{row.late_minutes} د
                                </span>
                              ) : row.first_arrival ? (
                                <span className="badge badge-green">في الموعد</span>
                              ) : (
                                '—'
                              )}
                            </td>
                            <td>
                              {row.live_zone?.dist_m != null
                                ? `${row.live_zone.dist_m} م`
                                : row.dist_m != null
                                  ? `${row.dist_m} م`
                                  : '—'}
                            </td>
                          </tr>
                        );
                      })}
                      {!filteredSummary.length && (
                        <tr>
                          <td colSpan="8" className="empty">
                            لا توجد بيانات مطابقة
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
                      <AlertTriangle size={18} /> تنبيهات النطاق والشبكة
                    </h2>
                    <span>{alerts.length} تنبيه</span>
                  </div>
                  <div className="activity-list">
                    {alerts.slice(0, 8).map((a, idx) => (
                      <div className="activity" key={`${a.ts}-${idx}`}>
                        <span
                          className={`activity-dot ${
                            a.alert_type === 'returned' ? 'arrival' : 'alert'
                          }`}
                        />
                        <div>
                          <b>
                            {a.name} · {alertTypeLabel(a.alert_type)}
                          </b>
                          <small>
                            {a.details || (a.dist_m != null ? `${a.dist_m} متر` : '')}
                          </small>
                        </div>
                        <time>{a.time}</time>
                      </div>
                    ))}
                    {!alerts.length && (
                      <p className="muted">لا توجد مخالفات خروج أو انفصال عن الشبكة اليوم.</p>
                    )}
                  </div>
                </section>

                <MapPanel radius={data.radius_m} />

                <section className="panel">
                  <h2>آخر الحركات</h2>
                  <div className="activity-list">
                    {[...(data.records || [])]
                      .sort((a, b) => b.ts - a.ts)
                      .slice(0, 8)
                      .map((r, i) => (
                        <div className="activity" key={r.id || `${r.ts}-${i}`}>
                          <span className={`activity-dot ${r.kind}`} />
                          <div>
                            <b>{r.name}</b>
                            <small>
                              {r.kind === 'arrival' ? 'حضور' : 'انصراف'} · {r.time}
                              {r.dist_m != null ? ` · ${r.dist_m} م` : ''} ·{' '}
                              {methodLabel(r.method)}
                            </small>
                          </div>
                          <time>{r.day}</time>
                        </div>
                      ))}
                    {!data.records?.length && (
                      <p className="muted">لا توجد حركات مسجلة لهذا اليوم.</p>
                    )}
                  </div>
                </section>
              </div>
            </div>
          </>
        )}

        {tab === 'all' && (
          <section className="panel">
            <div className="panel-title">
              <h2>
                <ListChecks size={18} /> سجل جميع الحركات التاريخية
              </h2>
              <span>{filteredRecords.length} حركة</span>
            </div>

            <div className="filter-bar">
              <div className="input-wrap compact-input">
                <Search size={15} />
                <input
                  type="search"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="بحث بالاسم أو التاريخ (YYYY-MM-DD) أو الملاحظة…"
                />
              </div>
              <select
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
                aria-label="تصفية نوع الحركة"
              >
                <option value="all">كل الحركات</option>
                <option value="arrival">حضور فقط</option>
                <option value="departure">انصراف فقط</option>
              </select>
            </div>

            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>التاريخ</th>
                    <th>الوقت</th>
                    <th>الاسم</th>
                    <th>الحركة</th>
                    <th>المسافة</th>
                    <th>الدقة</th>
                    <th>الطريقة</th>
                    <th>الإشعار</th>
                    <th>ملاحظة</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredRecords.map((r, idx) => (
                    <tr key={r.id || `${r.ts}-${idx}`}>
                      <td>{r.day}</td>
                      <td>{r.time}</td>
                      <td>
                        <b>{r.name}</b>
                      </td>
                      <td>
                        <span
                          className={`status-tag ${
                            r.kind === 'arrival' ? 'present' : 'departed'
                          }`}
                        >
                          {r.kind === 'arrival' ? 'حضور' : 'انصراف'}
                        </span>
                      </td>
                      <td>{r.dist_m != null ? `${r.dist_m} م` : '—'}</td>
                      <td>{r.acc_m != null ? `±${r.acc_m} م` : '—'}</td>
                      <td>
                        <span
                          className={`badge ${
                            r.method?.includes('wifi') || r.method === 'qr+gps'
                              ? 'badge-green'
                              : r.method === 'manual'
                                ? 'badge-warn'
                                : 'badge-muted'
                          }`}
                        >
                          {methodLabel(r.method)}
                        </span>
                      </td>
                      <td>{r.emailed ? 'تم' : 'لم يتم'}</td>
                      <td>{r.note || '—'}</td>
                    </tr>
                  ))}
                  {!filteredRecords.length && (
                    <tr>
                      <td colSpan="9" className="empty">
                        لا توجد سجلات مطابقة
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {tab === 'qr' && <QrKioskPanel onUnauthorized={onSessionExpired} />}

        {tab === 'manage' && session.role === 'admin' && (
          <StaffManagerPanel
            people={data.people || []}
            serverDay={data.server_day}
            onChanged={load}
            onUnauthorized={onSessionExpired}
          />
        )}
      </main>
      <footer>
        © {new Date().getFullYear()} {FACULTY}
      </footer>
    </div>
  );
}

function Stat({ icon, label, value, danger = false }) {
  return (
    <div className={`stat-card ${danger ? 'stat-danger' : ''}`}>
      <div className="stat-icon">{icon}</div>
      <div>
        <strong>{value}</strong>
        <span>{label}</span>
      </div>
    </div>
  );
}
