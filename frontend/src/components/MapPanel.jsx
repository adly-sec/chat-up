import React from 'react';
import { MapPin, Navigation } from 'lucide-react';
import { ADDRESS, FACULTY, MAP_EMBED, MAP_LINK } from '../constants';

export default function MapPanel({ radius, title = FACULTY, address = ADDRESS }) {
  return (
    <section className="map-panel">
      <div className="section-title">
        <div>
          <MapPin size={18} />
          <b>موقع الكلية</b>
        </div>
        <span>نطاق التسجيل: {radius || 200} متر</span>
      </div>
      <div className="map-frame">
        <iframe
          title={`خريطة ${title}`}
          src={MAP_EMBED}
          loading="lazy"
          referrerPolicy="no-referrer-when-downgrade"
        />
      </div>
      <div className="map-meta">
        <div>
          <b>{title}</b>
          <small>{address}</small>
        </div>
        <a href={MAP_LINK} target="_blank" rel="noreferrer">
          <Navigation size={16} /> الاتجاهات
        </a>
      </div>
    </section>
  );
}
