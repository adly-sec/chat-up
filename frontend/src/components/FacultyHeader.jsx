import React from 'react';
import { GraduationCap } from 'lucide-react';
import { FACULTY, OFFICIAL } from '../constants';

export default function FacultyHeader({ compact = false, title = FACULTY, officialUrl = OFFICIAL }) {
  return (
    <div className={`faculty-head ${compact ? 'compact' : ''}`}>
      <div className="faculty-mark">
        <GraduationCap size={27} />
      </div>
      <div className="faculty-copy">
        <strong>{title}</strong>
        <span>نظام إلكتروني لتسجيل ومتابعة الحضور والانصراف</span>
      </div>
      <a className="official-link" href={officialUrl} target="_blank" rel="noreferrer">
        الموقع الرسمي للكلية
      </a>
    </div>
  );
}
