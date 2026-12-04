/** Sprouts' line icons (drawn for these screens; stroke = currentColor). */
import React from 'react';

type P = { size?: number; className?: string; title?: string };

function Svg({
  size = 24,
  className,
  title,
  children,
  vb = 24,
}: P & { children: React.ReactNode; vb?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox={`0 0 ${vb} ${vb}`}
      fill="none"
      stroke="currentColor"
      strokeWidth={vb === 48 ? 2 : 1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      aria-hidden={title ? undefined : true}
      role={title ? 'img' : undefined}
    >
      {title ? <title>{title}</title> : null}
      {children}
    </svg>
  );
}

// -- big icons (48 grid): the rail, At a glance, Child Records ---------------------------------

export const Home = (p: P) => (
  <Svg {...p} vb={48}>
    <path d="M5 23 24 6l19 17" />
    <path d="M10 19v22h28V19" />
    <path d="M20 41V30a4 4 0 0 1 8 0v11" />
  </Svg>
);

export const Records = (p: P) => (
  <Svg {...p} vb={48}>
    <path d="M4 12h12l3 4h25v26H4z" />
    <path d="M4 12V8h12" />
    <circle cx="15" cy="25" r="3" />
    <circle cx="24" cy="23" r="3" />
    <circle cx="33" cy="25" r="3" />
    <path d="M9 37c0-4 3-6 6-6s6 2 6 6M18 35c0-4 3-6 6-6s6 2 6 6M27 37c0-4 3-6 6-6s6 2 6 6" />
  </Svg>
);

export const Clipboard = (p: P) => (
  <Svg {...p} vb={48}>
    <rect x="9" y="8" width="30" height="36" rx="3" />
    <path d="M18 8V5h12v3M18 8h12v4H18z" />
    <path d="m14 20 2 2 4-4M14 29l2 2 4-4M24 20h10M24 29h10M24 37h10" />
    <rect x="14" y="34" width="5" height="5" />
  </Svg>
);

export const Ear = (p: P) => (
  <Svg {...p} vb={48}>
    <path d="M17 20a11 11 0 1 1 20 7c-3 4-6 5-6 10a6 6 0 0 1-11 2" />
    <path d="M23 21a5 5 0 1 1 8 5c-1 1-2 2-2 4" />
    <path d="M10 14c-3 4-3 11 0 15M6 11c-5 7-5 15 0 21" />
  </Svg>
);

export const Chain = (p: P) => (
  <Svg {...p} vb={48}>
    <path d="M20 17h-8a7 7 0 0 0 0 14h8a7 7 0 0 0 7-7" />
    <path d="M28 31h8a7 7 0 0 0 0-14h-8a7 7 0 0 0-7 7" />
  </Svg>
);

export const Handshake = (p: P) => (
  <Svg {...p} vb={48}>
    <path d="M3 18l8-4 6 2 7-3 7 4 5-2 9 4" />
    <path d="M17 16l-6 7 3 3 6-4 4 3" />
    <path d="M11 23l9 10 4-1 4 3 4-2 3 1 3-4-9-9" />
    <path d="M3 18l6 12M45 19l-6 12" />
  </Svg>
);

export const Family = (p: P) => (
  <Svg {...p} vb={48}>
    <circle cx="24" cy="21" r="4" />
    <circle cx="13" cy="26" r="4" />
    <circle cx="35" cy="26" r="4" />
    <path d="M16 40c0-5 3-9 8-9s8 4 8 9M5 42c0-5 3-8 8-8 2 0 3 0 4 1M43 42c0-5-3-8-8-8-2 0-3 0-4 1" />
    <path d="M24 6v4M16 9l2 3M32 9l-2 3M11 14l3 2M37 14l-3 2" />
  </Svg>
);

export const Chart = (p: P) => (
  <Svg {...p} vb={48}>
    <path d="M3 44h42" />
    <path d="M7 44v-8h5v8M17 44V30h5v14M27 44V25h5v19M37 44V20h5v24" />
    <path d="m6 22 8-8 8 6 9-10 10 4" />
    <circle cx="6" cy="22" r="2" />
    <circle cx="14" cy="14" r="2" />
    <circle cx="22" cy="20" r="2" />
    <circle cx="31" cy="10" r="2" />
    <circle cx="41" cy="14" r="2" />
  </Svg>
);

export const Settings = (p: P) => (
  <Svg {...p} vb={48}>
    <path d="M21 4h6l1 5 4 2 5-3 4 4-3 5 2 4 5 1v6l-5 1-2 4 3 5-4 4-5-3-4 2-1 5h-6l-1-5-4-2-5 3-4-4 3-5-2-4-5-1v-6l5-1 2-4-3-5 4-4 5 3 4-2z" />
    <circle cx="24" cy="21" r="5" />
    <path d="M15 35c1-5 5-8 9-8s8 3 9 8" />
  </Svg>
);

export const Headset = (p: P) => (
  <Svg {...p} vb={48}>
    <path d="M9 27v-5a15 15 0 0 1 30 0v5" />
    <rect x="6" y="26" width="6" height="11" rx="3" />
    <rect x="36" y="26" width="6" height="11" rx="3" />
    <path d="M39 37c0 5-5 7-11 7" />
    <circle cx="25" cy="44" r="2" />
  </Svg>
);

export const ReportDoc = (p: P) => (
  <Svg {...p} vb={48}>
    <rect x="9" y="6" width="32" height="38" rx="2" />
    <path d="M5 11v33M15 14h20M15 21h20M15 28h8M15 35h8" />
    <rect x="28" y="29" width="7" height="8" rx="1" />
  </Svg>
);

export const Transfer = (p: P) => (
  <Svg {...p} vb={48}>
    <circle cx="14" cy="8" r="4" />
    <circle cx="34" cy="8" r="4" />
    <path d="M8 44V22a6 6 0 0 1 12 0M40 44V22a6 6 0 0 0-12 0" />
    <path d="M12 44V30M36 44V30" />
    <circle cx="24" cy="28" r="7" />
    <path d="M20 28h8m-3-3 3 3-3 3" />
  </Svg>
);

export const Alert = (p: P) => (
  <Svg {...p}>
    <path d="M12 3 2 20h20z" />
    <path d="M12 9v5" />
    <circle cx="12" cy="17" r=".6" fill="currentColor" />
  </Svg>
);

// -- small icons (24 grid) ------------------------------------------------------------------

export const ChevronRight = (p: P) => (
  <Svg {...p}>
    <path d="m9 5 7 7-7 7" />
  </Svg>
);
export const ChevronDown = (p: P) => (
  <Svg {...p}>
    <path d="m6 9 6 6 6-6" />
  </Svg>
);
export const ArrowRight = (p: P) => (
  <Svg {...p}>
    <path d="M4 12h15m-6-6 6 6-6 6" />
  </Svg>
);
export const Clock = (p: P) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 7v5l3 2" />
  </Svg>
);
export const ClockAlert = (p: P) => (
  <Svg {...p}>
    <path d="M17 4.5A9 9 0 1 0 21 12" />
    <path d="M12 7v5l3 2M20 3v5M20 11v.5" />
  </Svg>
);
export const AlertCircle = (p: P) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 7v6" />
    <circle cx="12" cy="16.5" r=".6" fill="currentColor" />
  </Svg>
);
export const CheckCircle = (p: P) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="9" />
    <path d="m8 12 3 3 5-6" />
  </Svg>
);
export const MinusCircle = (p: P) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="9" />
    <path d="M8 12h8" />
  </Svg>
);
export const Info = (p: P) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 11v6" />
    <circle cx="12" cy="7.5" r=".6" fill="currentColor" />
  </Svg>
);
export const History = (p: P) => (
  <Svg {...p}>
    <path d="M4 12a8 8 0 1 0 2.5-5.8L4 8.5" />
    <path d="M4 4v4.5h4.5M12 8v4l3 2" />
  </Svg>
);
export const Pulse = (p: P) => (
  <Svg {...p}>
    <path d="M2 12h4l3-7 4 14 3-7h6" />
  </Svg>
);
export const Users = (p: P) => (
  <Svg {...p}>
    <circle cx="9" cy="8" r="3" />
    <path d="M3 20c0-4 3-6 6-6s6 2 6 6" />
    <circle cx="17" cy="9" r="2.5" />
    <path d="M17 14c2.5 0 4.5 2 4.5 5" />
  </Svg>
);
export const UserPlus = (p: P) => (
  <Svg {...p}>
    <circle cx="9" cy="8" r="3.5" />
    <path d="M2.5 20c0-4 3-6.5 6.5-6.5s6.5 2.5 6.5 6.5M19 8v6M16 11h6" />
  </Svg>
);
export const User = (p: P) => (
  <Svg {...p}>
    <circle cx="12" cy="8" r="4" />
    <path d="M4 21c0-4.5 3.5-7 8-7s8 2.5 8 7" />
  </Svg>
);
export const Lock = (p: P) => (
  <Svg {...p}>
    <rect x="5" y="11" width="14" height="10" rx="2" />
    <path d="M8 11V8a4 4 0 0 1 8 0v3" />
  </Svg>
);
export const Search = (p: P) => (
  <Svg {...p}>
    <circle cx="11" cy="11" r="6" />
    <path d="m20 20-4.5-4.5" />
  </Svg>
);
export const Mail = (p: P) => (
  <Svg {...p}>
    <rect x="3" y="5" width="18" height="14" rx="1.5" />
    <path d="m3.5 6 8.5 7 8.5-7" />
  </Svg>
);
export const Phone = (p: P) => (
  <Svg {...p}>
    <path d="M5 3h4l2 5-3 2a12 12 0 0 0 6 6l2-3 5 2v4a2 2 0 0 1-2 2A17 17 0 0 1 3 5a2 2 0 0 1 2-2z" />
  </Svg>
);
export const Doc = (p: P) => (
  <Svg {...p}>
    <path d="M6 3h8l5 5v13H6z" />
    <path d="M14 3v5h5" />
  </Svg>
);

export const HISTORY_ICONS: Record<string, (p: P) => React.ReactElement> = {
  mail: Mail,
  check: CheckCircle,
  phone: Phone,
  doc: Doc,
};

export const GLANCE_ICONS: Record<string, (p: P) => React.ReactElement> = {
  ear: Ear,
  clipboard: Clipboard,
  chart: Chart,
  link: Chain,
  family: Family,
  transfer: Transfer,
};
