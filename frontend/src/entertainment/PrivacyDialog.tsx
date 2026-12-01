import {DialogShell} from "./DialogShell";
import "./privacy.css";

export const privacyEvent = "boban:open-privacy";
export const openPrivacy = () => window.dispatchEvent(new CustomEvent(privacyEvent));

export function PrivacyDialog({onClose}: {onClose: () => void}) {
 return <DialogShell label="数据与隐私" onClose={onClose} size="large" className="bb-privacy">
  <h2 className="bb-dialog-title">数据与隐私</h2>
  <p className="bb-dialog-lead">这是自行部署的软件，正式使用前，部署者需要提供自己的隐私政策。</p>
  <section aria-labelledby="privacy-see">
   <h3 id="privacy-see">处理哪些资料</h3>
   <p>你填写的内容，以及部署者接入的数据源提供的账号和直播互动资料。演示模式只用虚构内容。软件本身不发送使用统计。</p>
  </section>
  <section aria-labelledby="privacy-ai">
   <h3 id="privacy-ai">AI 分析</h3>
   <p>默认关闭。部署者打开后，分析所需的资料会发送给所配置的大模型服务。部署者打开作品音视频分析后，公开作品会保存到部署者的服务器，截图会发送给大模型服务；如果配置了语音识别，作品声音也会发送给语音识别服务。</p>
  </section>
  <section aria-labelledby="privacy-login">
   <h3 id="privacy-login">抖音登录</h3>
   <p>默认关闭。部署者打开并经你同意后，登录 Cookie 会加密保存在部署者的服务器上，并会发送给抖音和第三方数据服务 TikHub。断开连接、移除账号或清空资料后，不再使用这份登录，归档里也不保留 Cookie；但无法撤回已经发送给 TikHub 的 Cookie，也无法清除另外做的备份。</p>
  </section>
  <section aria-labelledby="privacy-notify">
   <h3 id="privacy-notify">短信和问题反馈</h3>
   <p>默认关闭。部署者打开短信登录后，手机号和验证码会发送给腾讯云短信。部署者开启飞书通知后，你提交的反馈文字、页面、版本和错误编号会发到飞书群；截图只保存在部署者的服务器上。</p>
  </section>
  <section aria-labelledby="privacy-where">
   <h3 id="privacy-where">存在哪、怎么删</h3>
   <p>存在运行本软件的机器上，由部署者负责保管、备份和删除。移除账号或清空资料时，原记录可能先归档在这台机器上；需要彻底删除，请联系部署者。</p>
  </section>
  <div className="bb-dialog-actions"><button type="button" className="btn btn-primary" onClick={onClose}>知道了</button></div>
 </DialogShell>;
}
