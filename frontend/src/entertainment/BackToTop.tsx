import {useEffect, useState} from "react";
import {Icon} from "./design";
import "./backToTop.css";

/** G12 / MOB-20：手机上长页面（播前 7–8 屏、画像展开 5 屏、复盘 4 屏）滚过 3 屏后，
    右下角出「回到顶部」。陪跑页不出（那里各区自己滚，右下角还有小窗）。只在手机宽度显示（样式控制）。 */
export const BACK_TO_TOP_SCREENS = 3;

export function BackToTop({route}: {route: string}) {
 const [shown, setShown] = useState(false);
 useEffect(() => {
  if (route === "live") {setShown(false); return;}
  const check = () => setShown(window.scrollY > window.innerHeight * (BACK_TO_TOP_SCREENS - 1));
  check();
  window.addEventListener("scroll", check, {passive: true});
  window.addEventListener("resize", check);
  return () => {window.removeEventListener("scroll", check); window.removeEventListener("resize", check);};
 }, [route]);
 if (!shown) return null;
 const reduce = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
 return <button type="button" className="back-to-top" aria-label="回到顶部" onClick={() => window.scrollTo({top: 0, behavior: reduce ? "auto" : "smooth"})}><Icon name="chevron"/></button>;
}
