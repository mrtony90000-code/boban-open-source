import {useState, type CSSProperties, type ReactNode} from "react";

// The approved Claude preview's static SVG paths, ported to JSX. Never accepts HTML from data.
const icons: Record<string, ReactNode> = {
  link: <><path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/></>,
  user: <><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 4-6 8-6s8 2 8 6"/></>,
  calendar: <><rect x="3" y="5" width="18" height="16" rx="3"/><path d="M8 3v4M16 3v4M3 10h18M8 14h5M8 17h8"/></>,
  play: <><rect x="3" y="3" width="18" height="18" rx="4"/><path d="M10 8.5v7l6-3.5z"/></>,
  chart: <><rect x="3" y="3" width="18" height="18" rx="4"/><path d="M8 16v-4M12 16V8M16 16v-6"/></>,
  check: <><path d="M5 12.5l4.5 4.5L19 7.5"/></>,
  x: <><path d="M6 6l12 12M18 6L6 18"/></>,
  arrow: <><path d="M5 12h14M13 6l6 6-6 6"/></>,
  chevron: <><path d="M6 9l6 6 6-6"/></>,
  right: <><path d="M9 6l6 6-6 6"/></>,
  music: <><path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/></>,
  note: <><path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/></>,
  smile: <><circle cx="12" cy="12" r="9"/><path d="M8.5 14.5a4.5 4.5 0 0 0 7 0M9 9.5h.01M15 9.5h.01"/></>,
  users: <><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c0-3.5 3-5.5 6.5-5.5s6.5 2 6.5 5.5"/><path d="M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14.8c2.2.6 3.5 2.4 3.5 5.2"/></>,
  userplus: <><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c0-3.5 3-5.5 6.5-5.5s6.5 2 6.5 5.5M19 8v6M16 11h6"/></>,
  hash: <><path d="M5 9h14M5 15h14M10 4l-2 16M16 4l-2 16"/></>,
  file: <><rect x="4" y="3" width="16" height="18" rx="3"/><path d="M8 8h8M8 12h8M8 16h5"/></>,
  bar: <><path d="M6 20v-6M12 20V6M18 20v-10"/></>,
  chat: <><path d="M4 5h16v11H9l-5 4z"/><path d="M8.5 10.5h.01M12 10.5h.01M15.5 10.5h.01"/></>,
  clock: <><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></>,
  gift: <><rect x="3" y="8" width="18" height="5" rx="1"/><path d="M5 13v8h14v-8M12 8v13M12 8S10.5 3 8 4s0 4 4 4zM12 8s1.5-5 4-4 0 4-4 4z"/></>,
  heart: <><path d="M12 20s-7.5-4.6-7.5-10A4.3 4.3 0 0 1 12 7.3 4.3 4.3 0 0 1 19.5 10C19.5 15.4 12 20 12 20z"/></>,
  edit: <><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M14 6l4 4"/></>,
  copy: <><rect x="8" y="8" width="12" height="12" rx="2.5"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/></>,
  expand: <><path d="M4 10V4h6M20 14v6h-6M4 4l6 6M20 20l-6-6"/></>,
  shrink: <><path d="M10 4v6H4M14 20v-6h6M4 4l6 6M20 20l-6-6"/></>,
  bulb: <><path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2V16h5v-.1c0-.8.4-1.5 1-2A6 6 0 0 0 12 3z"/></>,
  info: <><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></>,
  leaf: <><path d="M5 19c0-8 5-13 15-14-1 10-6 15-14 15"/><path d="M5 19l7-7"/></>,
  spark: <><path d="M12 3l2 6 6 2-6 2-2 6-2-6-6-2 6-2z"/></>,
  star: <><path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"/></>,
  moon: <><path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/></>,
  mic: <><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/></>,
  guitar: <><path d="M14 10l6-6M18 2l4 4"/><path d="M11.5 9.5a4 4 0 0 0-5.3.4c-1 1-.8 2.4-2 3.5-1.6 1.6-.9 4.2.8 5.6 1.4 1.7 4 2.4 5.6.8 1.1-1.2 2.5-1 3.5-2a4 4 0 0 0 .4-5.3z"/><circle cx="9.5" cy="14.5" r="1.3"/></>,
  headphones: <><path d="M4 15v-3a8 8 0 0 1 16 0v3"/><rect x="3" y="14" width="5" height="7" rx="2"/><rect x="16" y="14" width="5" height="7" rx="2"/></>,
  volumeoff: <><path d="M11 5L6 9H3v6h3l5 4z"/><path d="M16 9l5 6M21 9l-5 6"/></>,
  pause: <><path d="M9 5v14M15 5v14"/></>,
  eye: <><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></>,
  sliders: <><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></>,
  wifi: <><path d="M2 9a15 15 0 0 1 20 0M5.5 12.5a10 10 0 0 1 13 0M9 16a5 5 0 0 1 6 0M12 20h.01"/></>,
  search: <><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></>,
  refresh: <><path d="M20 11a8 8 0 0 0-14.6-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.6 4.5L20 16M20 20v-4h-4"/></>,
  lock: <><rect x="5" y="11" width="14" height="10" rx="2.5"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></>,
  focus: <><circle cx="12" cy="12" r="3"/><path d="M3 8V5a2 2 0 0 1 2-2h3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3"/></>,
  robot: <><rect x="4" y="8" width="16" height="11" rx="4"/><path d="M12 4v4M9 13h.01M15 13h.01M2 13v2M22 13v2"/></>,
};
export function Icon({name, className = ""}: {name: string; className?: string}) {
  return <svg className={`ic ${className}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{icons[name] || icons.info}</svg>;
}
export const DesignIcon = Icon;
export function Avatar({account, size = 56, className = ""}: {account?: any; size?: number; className?: string}) {
  const style = {"--s": `${size}px`} as CSSProperties;
  const name = String(account?.nickname || account?.name || "未选择账号");
  const src = account?.avatar || account?.avatar_url;
  const identity = `${account?.id || name}:${src || ""}`;
  const [failedIdentity, setFailedIdentity] = useState<string | null>(null);
  return src && failedIdentity !== identity ? <img className={`avatar ${className}`} style={style} src={src} alt="" referrerPolicy="no-referrer" loading="lazy" decoding="async" onError={() => setFailedIdentity(identity)}/> : <span className={`avatar av-warm ${className}`} style={style} aria-hidden="true"><span>{name.slice(0, 1)}</span><i/></span>;
}
export const DesignAvatar = Avatar;
export function PlatformLogo({platform, size = 36}: {platform: string; size?: number}) {
  return <span className="plogo plogo-text" style={{"--s": `${size}px`} as CSSProperties} aria-hidden="true">{platform === "kuaishou" ? "快" : "抖"}</span>;
}
