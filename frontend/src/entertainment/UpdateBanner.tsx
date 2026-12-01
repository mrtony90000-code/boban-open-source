import {useEffect, useState} from "react";
import {newerBuild, versionEvent} from "./version-check";

/** 「有新版本，点击刷新」：线上已发新版本时出现；不自动刷新，主播自己点。 */
export function UpdateBanner() {
 const [available, setAvailable] = useState(() => !!newerBuild());
 const [hidden, setHidden] = useState(false);
 useEffect(() => {
  const found = () => {setAvailable(true); setHidden(false);};
  window.addEventListener(versionEvent, found);
  return () => window.removeEventListener(versionEvent, found);
 }, []);
 if (!available || hidden) return null;
 return <div className="update-banner" role="status">
  <span>播伴AI有新版本</span>
  <button type="button" className="update-banner-go" onClick={() => location.reload()}>点击刷新</button>
  <button type="button" className="update-banner-close" aria-label="稍后再说" onClick={() => setHidden(true)}>×</button>
 </div>;
}
