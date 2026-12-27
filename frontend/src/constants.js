export const FACULTY = 'كلية التربية النوعية - جامعة أسيوط';
export const ADDRESS = 'شارع كورنيش النيل، الحمراء، أسيوط، مصر';
export const OFFICIAL = 'https://aun.gov.eg/specific-education/';
export const FACULTY_PLACE_ID = 'ChIJuU6QAY0LRRQRYPJ2TqUdTSE';
export const DEFAULT_RADIUS_M = 150;

const MAP_QUERY = encodeURIComponent(
  'Faculty of Specific Education Assiut University, Assiut, Egypt'
);

export const MAP_LINK = `https://www.google.com/maps/search/?api=1&query=${MAP_QUERY}&query_place_id=${FACULTY_PLACE_ID}`;
export const MAP_EMBED = `https://www.google.com/maps?q=place_id:${FACULTY_PLACE_ID}&output=embed`;

export function safeGetStorage(key, fallback = '') {
  try {
    return window.localStorage.getItem(key) || fallback;
  } catch {
    return fallback;
  }
}

export function safeSetStorage(key, value) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Ignore storage quota or private-mode restrictions.
  }
}

export function safeRemoveStorage(key) {
  try {
    window.localStorage.removeItem(key);
  } catch {
    // Ignore storage errors.
  }
}

export function getOrCreateDeviceId() {
  const existing = safeGetStorage('att_device_id', '');
  if (existing) return existing;
  const generated =
    (typeof crypto !== 'undefined' && crypto.randomUUID && crypto.randomUUID()) ||
    `dev-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  safeSetStorage('att_device_id', generated);
  return generated;
}

export function formatDuration(minutes) {
  if (!minutes || minutes <= 0) return '—';
  const hrs = Math.floor(minutes / 60);
  const mins = minutes % 60;
  if (hrs === 0) return `${mins} د`;
  if (mins === 0) return `${hrs} س`;
  return `${hrs} س ${mins} د`;
}

export function methodLabel(method) {
  switch (method) {
    case 'wifi+qr+gps':
      return 'Wi-Fi + QR + GPS';
    case 'wifi+gps':
      return 'Wi-Fi + GPS';
    case 'qr+gps':
      return 'QR + GPS';
    case 'manual':
      return 'يدوي';
    default:
      return 'GPS';
  }
}

export function zoneStatusMeta(status) {
  switch (status) {
    case 'in_zone':
      return { label: 'داخل النطاق', cls: 'badge-green', alert: false };
    case 'out_of_zone':
      return { label: 'خارج النطاق!', cls: 'badge-red', alert: true };
    case 'wrong_network':
      return { label: 'خارج واي فاي الكلية!', cls: 'badge-red', alert: true };
    case 'disconnected':
      return { label: 'انفصل عن الشبكة!', cls: 'badge-red', alert: true };
    case 'stale':
      return { label: 'انقطعت النبضات', cls: 'badge-warn', alert: true };
    default:
      return { label: '—', cls: 'badge-muted', alert: false };
  }
}

export function alertTypeLabel(type) {
  switch (type) {
    case 'out_of_zone':
      return 'خروج عن النطاق الجغرافي';
    case 'wrong_network':
      return 'تغيير الشبكة عن واي فاي الكلية';
    case 'disconnected':
      return 'انفصال الجهاز عن راوتر الكلية';
    case 'returned':
      return 'عودة الجهاز إلى النطاق';
    default:
      return type || 'تنبيه';
  }
}
