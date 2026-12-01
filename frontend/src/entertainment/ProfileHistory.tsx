/* D13「以前的画像」：每版只写「这一版改了什么」，可以恢复到某一版（恢复会存成新的一版，以前的都还在）。
   固定边界和免责说明不列。条目按新到旧排，第一条就是现在用的这一版。 */

import "./profileHistory.css";

export type HistoryItem = {
  revision: number;
  updated_at?: string;
  /** 后端算好的改动说明；null 表示不知道（最早那几版）。 */
  changes?: string[] | null;
  input_provenance?: { legacy_simulated?: boolean } | null;
};

/** 「11月11日 14:05 的画像」。 */
export function historyTitle(at: unknown): string {
  const date = typeof at === "string" ? new Date(at) : null;
  if (!date || Number.isNaN(date.getTime())) return "早先的画像";
  return `${date.getMonth() + 1}月${date.getDate()}日 ${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")} 的画像`;
}

/** 后端最多给 30 版；不满 30 版时最后一条就是第一版。 */
const HISTORY_LIMIT = 30;

export function ProfileHistory({
  items,
  busy = false,
  dirty = false,
  canRestore = true,
  running = false,
  onRestore,
}: {
  items: HistoryItem[];
  busy?: boolean;
  /** 画像页还有没保存的修改：先保存或放弃，才能恢复。 */
  dirty?: boolean;
  canRestore?: boolean;
  /** 画像还在补全：补全会写回画像，恢复要等它补完。 */
  running?: boolean;
  onRestore: (revision: number, label: string) => void;
}) {
  if (!items.length) return <p className="hint">还没有以前的画像。</p>;
  return (
    <>
      {items.some((item) => item.input_provenance?.legacy_simulated) && (
        <p className="hint">其中有早期测试资料，不是主播本人的真实经历。</p>
      )}
      {running && canRestore && items.length > 1 && <p className="hint" role="status">画像还在补全，补完再恢复。</p>}
      {items.map((item, index) => (
        <article className="saved-evidence history-version" key={item.revision}>
          <b>
            {historyTitle(item.updated_at)}
            {index === 0 && <small className="history-now"> · 现在用的这一版</small>}
          </b>
          {Array.isArray(item.changes) ? (
            item.changes.length ? (
              <ul className="history-changes">
                {item.changes.map((line, n) => (
                  <li key={n}>{line}</li>
                ))}
              </ul>
            ) : (
              <p>这一版没有改内容。</p>
            )
          ) : (
            <p>{index === items.length - 1 && items.length < HISTORY_LIMIT ? "第一版画像。" : "更早的一版。"}</p>
          )}
          {index > 0 && canRestore && (
            <button
              type="button"
              className="btn btn-outline btn-sm"
              disabled={busy || dirty || running}
              title={running ? "画像还在补全，补完再恢复" : dirty ? "先保存或放弃本页修改" : undefined}
              onClick={() => onRestore(item.revision, historyTitle(item.updated_at))}
            >
              恢复到这一版
            </button>
          )}
        </article>
      ))}
    </>
  );
}
