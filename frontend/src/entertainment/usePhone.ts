/* 手机宽度（≤760px，与 mobile.css 一致）。随屏幕旋转、窗口缩放更新。 */
import { useEffect, useState } from "react";

export const PHONE_QUERY = "(max-width: 760px)";

export function usePhone() {
  const [phone, setPhone] = useState(() => typeof window.matchMedia === "function" && window.matchMedia(PHONE_QUERY).matches);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const query = window.matchMedia(PHONE_QUERY);
    const change = () => setPhone(query.matches);
    query.addEventListener?.("change", change);
    return () => query.removeEventListener?.("change", change);
  }, []);
  return phone;
}
