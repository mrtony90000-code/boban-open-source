/* W-2：同一页上「只读公开资料」「不代表平台认证」这类说明只出现一处，收进「说明 ⓘ」，点开再看。 */
import "./infoNote.css";

export const ACCOUNT_NOTE =
  "资料来自部署者接入的数据源，不用提供平台登录凭据。确认的是你要分析的公开账号，不代表平台官方身份认证或创作者授权。";

export function InfoNote({ text = ACCOUNT_NOTE, className = "" }: { text?: string; className?: string }) {
  return (
    <details className={`info-note ${className}`.trim()}>
      <summary>
        说明 <span aria-hidden="true">ⓘ</span>
      </summary>
      <p>{text}</p>
    </details>
  );
}
