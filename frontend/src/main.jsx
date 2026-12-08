import React, { useEffect, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { MapPin, Navigation, GraduationCap, Clock3, ShieldCheck, LogOut, RefreshCw, Download, Printer, Users, CalendarDays, CheckCircle2, XCircle, LocateFixed, LockKeyhole } from 'lucide-react';

const FACULTY = 'كلية التربية النوعية - جامعة أسيوط';
const ADDRESS = 'شارع كورنيش النيل، الحمراء، أسيوط، مصر';
const OFFICIAL = 'https://aun.gov.eg/specific-education/';
const MAP_QUERY = encodeURIComponent('Faculty of Specific Education Assiut University, Assiut, Egypt');
const FACULTY_PLACE_ID = 'ChIJuU6QAY0LRRQRYPJ2TqUdTSE';
const MAP_LINK = `https://www.google.com/maps/search/?api=1&query=${MAP_QUERY}&query_place_id=${FACULTY_PLACE_ID}`;
const MAP_EMBED = `https://www.google.com/maps?q=place_id:${FACULTY_PLACE_ID}&output=embed`;

async function api(url, options = {}) {
  const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store', ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok && !data.message) data.message = `حدث خطأ (${response.status})`;
  return { response, data };
}

function FacultyHeader({ compact = false }) {
  return <div className={`faculty-head ${compact ? 'compact' : ''}`}>
    <div className="faculty-mark"><GraduationCap size={27}/></div>
    <div className="faculty-copy"><strong>{FACULTY}</strong><span>نظام إلكتروني لتسجيل ومتابعة الحضور والانصراف</span></div>
    <a className="official-link" href={OFFICIAL} target="_blank" rel="noreferrer">الموقع الرسمي للكلية</a>
  </div>;
}

function MapPanel({ radius }) {
  return <section className="map-panel">
    <div className="section-title"><div><MapPin size={18}/><b>موقع الكلية</b></div><span>نطاق التسجيل: {radius || 200} متر</span></div>
    <div className="map-frame"><iframe title="خريطة كلية التربية النوعية - جامعة أسيوط" src={MAP_EMBED} loading="lazy" referrerPolicy="no-referrer-when-downgrade" /></div>
    <div className="map-meta"><div><b>{FACULTY}</b><small>{ADDRESS}</small></div><a href={MAP_LINK} target="_blank" rel="noreferrer"><Navigation size={16}/> الاتجاهات</a></div>
  </section>;
}

function AttendancePage() {
  const [people, setPeople] = useState([]);
  const [radius, setRadius] = useState(200);
  const [person, setPerson] = useState(localStorage.getItem('att_person') || '');
  const [pin, setPin] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);
  useEffect(() => { api('/api/public-config').then(({data}) => { if (data.ok) { setPeople(data.people || []); setRadius(data.radius_m || 200); } }).catch(() => setMessage({ok:false, text:'تعذر تحميل قائمة الأسماء. حاول تحديث الصفحة.'})); }, []);
  const scan = () => {
    if (!person) return setMessage({ok:false, text:'اختر اسمك أولاً.'});
    if (!navigator.geolocation) return setMessage({ok:false, text:'المتصفح لا يدعم تحديد الموقع.'});
    setBusy(true); setMessage({ok:true, text:'جارٍ تحديد موقعك بدقة…'});
    navigator.geolocation.getCurrentPosition(async pos => {
      try {
        const {data} = await api('/api/scan', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({person, pin, lat:pos.coords.latitude, lon:pos.coords.longitude, acc:pos.coords.accuracy})});
        setMessage({ok:data.ok, text:data.message || 'تم تنفيذ الطلب.'});
        if (data.ok) { localStorage.setItem('att_person', person); setPin(''); }
      } catch { setMessage({ok:false, text:'تعذر الاتصال بالخادم. حاول مرة أخرى.'}); }
      finally { setBusy(false); }
    }, () => { setBusy(false); setMessage({ok:false, text:'تعذر تحديد موقعك. فعّل خدمة الموقع واسمح للمتصفح باستخدامها.'}); }, {enableHighAccuracy:true, timeout:20000, maximumAge:0});
  };
  return <div className="page-shell"><FacultyHeader/><main className="attendance-layout">
    <section className="scan-card">
      <div className="card-icon"><LocateFixed size={25}/></div><p className="eyebrow">بوابة الطلاب والعاملين</p><h1>تسجيل الحضور والانصراف</h1>
      <p className="muted">يتم التحقق من وجودك داخل النطاق الجغرافي للكلية قبل اعتماد التسجيل.</p>
      <label htmlFor="person">الاسم</label><select id="person" value={person} onChange={e=>setPerson(e.target.value)}><option value="">اختر اسمك</option>{people.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select>
      <label htmlFor="pin">الرقم السري (PIN)</label><div className="pin-wrap"><LockKeyhole size={17}/><input id="pin" type="password" inputMode="numeric" autoComplete="off" value={pin} onChange={e=>setPin(e.target.value)} placeholder="أدخل الرقم السري"/></div>
      <button className="primary full" onClick={scan} disabled={busy}>{busy ? <><span className="spinner"/> جارٍ التحقق…</> : 'تسجيل الآن'}</button>
      {message && <div className={`notice ${message.ok?'success':'error'}`}>{message.text}</div>}
      <div className="privacy-note"><ShieldCheck size={17}/><span>يُستخدم موقع GPS للتحقق من نطاق الكلية وقت التسجيل فقط.</span></div>
    </section>
    <div className="side-column"><MapPanel radius={radius}/><div className="info-strip"><div><Clock3 size={18}/><span>التسجيل متاح وفق إعدادات الدوام المعتمدة</span></div><div><MapPin size={18}/><span>يشترط السماح بالوصول للموقع الجغرافي</span></div></div></div>
  </main><footer>© {new Date().getFullYear()} {FACULTY}</footer></div>;
}

function Login({ onLogin }) {
  const [user,setUser]=useState(''); const [password,setPassword]=useState(''); const [error,setError]=useState(''); const [busy,setBusy]=useState(false);
  const submit=async e=>{e.preventDefault();setBusy(true);setError('');try{const {data}=await api('/api/admin/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user,password})});if(data.ok)onLogin(data);else setError(data.message||'تعذر تسجيل الدخول');}catch{setError('تعذر الاتصال بالخادم');}finally{setBusy(false);}};
  return <div className="login-page"><div className="login-box"><FacultyHeader compact/><div className="login-content"><div className="card-icon"><ShieldCheck size={24}/></div><h1>دخول الإدارة</h1><p className="muted">سجّل الدخول لمتابعة سجلات الحضور والتقارير.</p><form onSubmit={submit}><label>اسم المستخدم</label><input value={user} onChange={e=>setUser(e.target.value)} autoComplete="username" required/><label>كلمة المرور</label><input type="password" value={password} onChange={e=>setPassword(e.target.value)} autoComplete="current-password" required/><button className="primary full" disabled={busy}>{busy?'جارٍ الدخول…':'تسجيل الدخول'}</button></form>{error&&<div className="notice error">{error}</div>}</div></div></div>;
}

function AdminDashboard({session,onLogout}) {
  const [data,setData]=useState({people:[],records:[],radius_m:200}); const [status,setStatus]=useState('جارٍ التحميل'); const [day,setDay]=useState(new Date().toLocaleDateString('en-CA')); const [all,setAll]=useState(false);
  const load=async()=>{setStatus('جارٍ التحديث…');try{const {data:d}=await api(`/api/admin/data?day=${all?'all':day}`);if(d.ok){setData(d);setStatus('متصل');}else setStatus(d.message||'تعذر التحديث');}catch{setStatus('تعذر الاتصال');}};
  useEffect(()=>{load();const timer=setInterval(load,60000);return()=>clearInterval(timer);},[day,all]);
  const daily=useMemo(()=>{const rows=data.records||[];const people=data.people||[];const by={};rows.forEach(r=>{const x=by[r.person]||(by[r.person]={arrival:null,departure:null,dist:null,emailed:true});if(r.kind==='arrival'&&!x.arrival){x.arrival=r;x.dist=r.dist_m;}if(r.kind==='departure')x.departure=r;if(!r.emailed)x.emailed=false;});return {by,people};},[data]);
  const present=Object.keys(daily.by).length; const inside=Object.values(daily.by).filter(x=>!x.departure).length; const left=Object.values(daily.by).filter(x=>x.departure).length; const absent=Math.max(0,daily.people.length-present);
  const exportCsv=()=>{const lines=[['التاريخ','الاسم','الحركة','الوقت','المسافة (م)','دقة GPS (م)','البريد']];(data.records||[]).forEach(r=>lines.push([r.day,r.name,r.kind==='arrival'?'حضور':'انصراف',r.time,r.dist_m,r.acc_m,r.emailed?'تم':'لم يتم']));const csv='\ufeff'+lines.map(row=>row.map(v=>'"'+String(v??'').replaceAll('"','""')+'"').join(',')).join('\r\n');const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));a.download=`attendance-${day}.csv`;a.click();URL.revokeObjectURL(a.href);};
  return <div className="admin-shell"><header className="admin-header"><FacultyHeader compact/><div className="header-actions"><span className="connection"><i/> {status}</span><span className="user-pill">{session.name} · {session.role==='admin'?'مسؤول':'عرض فقط'}</span><button className="ghost" onClick={load}><RefreshCw size={16}/> تحديث</button><button className="ghost" onClick={onLogout}><LogOut size={16}/> خروج</button></div></header>
    <main className="admin-main"><div className="toolbar"><div><h1>لوحة متابعة الحضور</h1><p className="muted">ملخص سجلات {all?'كل الأيام':day}</p></div><div className="toolbar-controls"><button className={!all?'tab active':'tab'} onClick={()=>setAll(false)}>اليوم</button><button className={all?'tab active':'tab'} onClick={()=>setAll(true)}>كل السجلات</button>{!all&&<input type="date" value={day} onChange={e=>setDay(e.target.value)}/>}<button onClick={exportCsv}><Download size={16}/> تصدير CSV</button><button onClick={()=>window.print()}><Printer size={16}/> طباعة</button></div></div>
    <div className="stats-grid"><Stat icon={<Users/>} label="إجمالي الأسماء" value={daily.people.length}/><Stat icon={<CheckCircle2/>} label="حاضر حالياً" value={inside}/><Stat icon={<LogOut/>} label="انصرف" value={left}/><Stat icon={<XCircle/>} label="لم يسجل" value={absent}/></div>
    <div className="dashboard-grid"><section className="panel"><div className="panel-title"><h2><CalendarDays size={18}/> سجل اليوم</h2><span>{data.records?.length||0} حركة</span></div><div className="table-scroll"><table><thead><tr><th>الاسم</th><th>الحالة</th><th>الحضور</th><th>الانصراف</th><th>المسافة</th><th>الإشعار</th></tr></thead><tbody>{daily.people.map(p=>{const x=daily.by[p.id];return <tr key={p.id}><td><b>{p.name}</b></td><td><span className={`status-tag ${!x?'absent':x.departure?'departed':'present'}`}>{!x?'لم يسجل':x.departure?'انصرف':'حاضر'}</span></td><td>{x?.arrival?.time||'—'}</td><td>{x?.departure?.time||'—'}</td><td>{x?.dist!=null?`${x.dist} م`:'—'}</td><td>{x?(x.emailed?'تم الإرسال':'لم يرسل'):'—'}</td></tr>;})}{!daily.people.length&&<tr><td colSpan="6" className="empty">لا توجد بيانات</td></tr>}</tbody></table></div></section>
      <div className="side-column"><MapPanel radius={data.radius_m}/><section className="panel"><h2>آخر الحركات</h2><div className="activity-list">{[...(data.records||[])].sort((a,b)=>b.ts-a.ts).slice(0,8).map((r,i)=><div className="activity" key={`${r.ts}-${i}`}><span className={`activity-dot ${r.kind}`}/><div><b>{r.name}</b><small>{r.kind==='arrival'?'تسجيل حضور':'تسجيل انصراف'} · {r.time} · {r.dist_m} متر</small></div><time>{r.day}</time></div>)}{!data.records?.length&&<p className="muted">لا توجد حركات مسجلة.</p>}</div></section></div></div>
    </main><footer>© {new Date().getFullYear()} {FACULTY}</footer></div>;
}
function Stat({icon,label,value}){return <div className="stat-card"><div className="stat-icon">{icon}</div><div><strong>{value}</strong><span>{label}</span></div></div>}
function AdminApp(){const [session,setSession]=useState(null);const [checked,setChecked]=useState(false);useEffect(()=>{api('/api/admin/me').then(({data})=>{if(data.ok)setSession(data);}).finally(()=>setChecked(true));},[]);const logout=async()=>{await api('/api/admin/logout',{method:'POST'});setSession(null);};if(!checked)return <div className="loading-screen">جارٍ التحقق من الجلسة…</div>;return session?<AdminDashboard session={session} onLogout={logout}/>:<Login onLogin={setSession}/>;}
function App(){return location.pathname.startsWith('/admin')?<AdminApp/>:<AttendancePage/>;}

createRoot(document.getElementById('root')).render(<React.StrictMode><App/></React.StrictMode>);
