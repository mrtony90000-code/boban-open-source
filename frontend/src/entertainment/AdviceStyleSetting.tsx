/* 陪跑设置里的「建议风格」——主播自己写一句希望建议怎么说（例如「多节目效果、多互怼、少煽情」）。
   按账号保存在后端，下一条建议就用上（陪跑中也生效），作为最高优先级的风格说明。 */
import {useEffect, useRef, useState} from "react";
import {api} from "./client";
import "./advice-style.css";

export const ADVICE_STYLE_MAX = 60;
export const ADVICE_STYLE_PLACEHOLDER = "例如：多节目效果、多互怼、少煽情";

type StyleResponse = {style?: string};

export function AdviceStyleSetting({accountId}: {accountId: string}) {
  const [saved, setSaved] = useState("");
  const [draft, setDraft] = useState("");
  const [status, setStatus] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const current = useRef(accountId);
  const typed = useRef(false); // the first load never overwrites what the streamer already typed
  useEffect(() => {
    current.current = accountId;
    typed.current = false;
    setSaved(""); setDraft(""); setStatus("idle");
    let alive = true;
    api(`/accounts/${encodeURIComponent(accountId)}/advice-style`).then((value) => {
      if (!alive) return;
      const style = typeof (value as StyleResponse)?.style === "string" ? (value as StyleResponse).style! : "";
      setSaved(style);
      if (!typed.current) setDraft(style);
    }).catch(() => undefined);
    return () => { alive = false; };
  }, [accountId]);
  const dirty = draft.trim() !== saved;
  async function save() {
    const key = accountId;
    setStatus("saving");
    try {
      const value = await api(`/accounts/${encodeURIComponent(key)}/advice-style`, "PUT", {style: draft.trim()}) as StyleResponse;
      if (key !== current.current) return;
      const style = typeof value?.style === "string" ? value.style : draft.trim();
      setSaved(style); setDraft(style); setStatus("saved");
    } catch {
      if (key === current.current) setStatus("error");
    }
  }
  return <div className="live-style-setting">
    <label htmlFor="live-advice-style">建议风格</label>
    <div className="live-style-row">
      <input id="live-advice-style" type="text" value={draft} maxLength={ADVICE_STYLE_MAX} placeholder={ADVICE_STYLE_PLACEHOLDER} onChange={(event) => { typed.current = true; setDraft(event.target.value); setStatus("idle"); }} onKeyDown={(event) => { if (event.key === "Enter" && dirty) void save(); }}/>
      <button type="button" className="btn btn-outline" disabled={!dirty || status === "saving"} onClick={() => void save()}>{status === "saving" ? "保存中" : "保存"}</button>
    </div>
    <small role="status">{status === "saved" ? "已保存，下一条建议就按这个风格写。" : status === "error" ? "没保存成功，请稍后再试。" : "写一句你希望建议怎么说，这个账号会记住；留空就按人设来。"}</small>
  </div>;
}
