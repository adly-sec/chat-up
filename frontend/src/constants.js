export const FACULTY = 'كلية التربية النوعية - جامعة أسيوط';
export const ADDRESS = 'شارع كورنيش النيل، الحمراء، أسيوط، مصر';
export const OFFICIAL = 'https://aun.gov.eg/specific-education/';
export const FACULTY_PLACE_ID = 'ChIJuU6QAY0LRRQRYPJ2TqUdTSE';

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
    case 'qr+gps':
      return 'QR + GPS';
    case 'manual':
      return 'يدوي';
    default:
      return 'GPS';
  }
}
