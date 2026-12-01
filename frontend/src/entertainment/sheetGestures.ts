import {useEffect, useRef, type RefObject} from "react";

/** G12 / MOB-23：手机底部弹层（「我的」「⋯」）——
    - 打开时锁住背后页面的滚动（在遮罩上滑动，背后页面不再跟着滚）；
    - 顶部画了拖动条，就真的能往下拖关：从拖动条/标题处，或弹层已经滚到顶时往下拖，
      拖过 80px（或快速一甩）就关，不够就弹回。 */
export const SHEET_CLOSE_DISTANCE = 80;

export function useBottomSheet(sheet: RefObject<HTMLElement | null>, onClose: () => void) {
 // onClose 常是内联函数；陪跑中每秒重渲染，若作依赖会在拖到一半时拆掉监听、弹层卡在半截。
 const onCloseRef = useRef(onClose);
 onCloseRef.current = onClose;
 useEffect(() => {
  const root = document.documentElement, body = document.body;
  const saved = [root.style.overflow, body.style.overflow];
  root.style.overflow = "hidden"; body.style.overflow = "hidden";
  return () => {root.style.overflow = saved[0]; body.style.overflow = saved[1];};
 }, []);
 useEffect(() => {
  const box = sheet.current;
  if (!box) return;
  let startY = 0, startAt = 0, delta = 0, dragging = false, tracking = false;
  const reset = () => {box.style.transform = ""; box.style.transition = "";};
  const start = (event: TouchEvent) => {
   if (event.touches.length !== 1) return;
   const target = event.target as Element | null;
   const onHandle = !!target?.closest?.("[data-sheet-handle]");
   // 内容区在中间滚动时不抢手势；只有拖动条/标题，或已经在顶部时才开始跟手。
   tracking = onHandle || box.scrollTop <= 0;
   dragging = false; delta = 0; startY = event.touches[0].clientY; startAt = Date.now();
  };
  const move = (event: TouchEvent) => {
   if (!tracking) return;
   delta = event.touches[0].clientY - startY;
   if (!dragging && delta > 6) dragging = true;
   if (!dragging) return;
   if (delta <= 0) {reset(); return;}
   if (event.cancelable) event.preventDefault();
   box.style.transition = "none";
   box.style.transform = `translateY(${delta}px)`;
  };
  const end = () => {
   if (!tracking) return;
   tracking = false;
   if (!dragging) return;
   const fling = delta > 30 && delta / Math.max(1, Date.now() - startAt) > 0.6;
   if (delta >= SHEET_CLOSE_DISTANCE || fling) onCloseRef.current();
   else {box.style.transition = "transform .18s ease"; box.style.transform = "";}
   dragging = false;
  };
  box.addEventListener("touchstart", start, {passive: true});
  box.addEventListener("touchmove", move, {passive: false});
  box.addEventListener("touchend", end);
  box.addEventListener("touchcancel", end);
  return () => {
   box.removeEventListener("touchstart", start);
   box.removeEventListener("touchmove", move);
   box.removeEventListener("touchend", end);
   box.removeEventListener("touchcancel", end);
   reset();
  };
 }, [sheet]);
}

/** 给写在 JSX 里的弹层用：和弹层一起挂载/卸载。 */
export function BottomSheetGestures({sheet, onClose}: {sheet: RefObject<HTMLElement | null>; onClose: () => void}) {
 useBottomSheet(sheet, onClose);
 return null;
}
