/* 登录、认领、注销页的提示：接口报错走统一的 ErrorNotice（说明 + 码 + 追踪号 + 复制）；
   页面自己的校验提示（例如手机号格式）和成功提示仍是一行字。 */
import {ErrorNotice} from "../ErrorNotice";
import type {Notice} from "../notice";

export type AuthMessageValue = {message: string; publicCode?: string; notice?: Notice; tone?: "error" | "ok"} | null | undefined;

export function AuthMessage({value, onDismiss, textId}: {value: AuthMessageValue; onDismiss?: () => void; textId?: string}) {
 if (!value) return null;
 if (value.tone === "ok") return <p className="auth-message is-ok" role="status">{value.message}</p>;
 if (value.notice) return <ErrorNotice notice={value.notice} standalone onDismiss={onDismiss} textId={textId}/>;
 return <p className="auth-message is-error" role="alert" id={textId}>{value.message}{value.publicCode && <span className="auth-code-ref">（{value.publicCode}）</span>}</p>;
}
