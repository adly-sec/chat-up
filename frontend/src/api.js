export async function api(url, options = {}) {
  const response = await fetch(url, {
    credentials: 'same-origin',
    cache: 'no-store',
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok && !data.message) {
    data.message = `حدث خطأ (${response.status})`;
  }
  return { response, data };
}

/**
 * Sanitize CSV cell values to prevent Excel/Spreadsheet Formula Injection.
 */
export function sanitizeCsvCell(value) {
  const str = String(value ?? '');
  const trimmedStart = str.replace(/^[\s]+/, '');
  const safe = /^[=+\-@\t\r]/.test(trimmedStart) ? `'${str}` : str;
  return `"${safe.replaceAll('"', '""')}"`;
}

export function downloadCsv(filename, rows) {
  const csv = '\ufeff' + rows.map((row) => row.map(sanitizeCsvCell).join(',')).join('\r\n');
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  link.click();
  URL.revokeObjectURL(link.href);
}
