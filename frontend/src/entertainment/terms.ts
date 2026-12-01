// 播伴AI 工作台术语表（第四批 S 线 I1 / T6 决定）。
// 新文案请从这里取词；旧叫法见 DEPRECATED_TERMS，`node frontend/scripts/term-scan.mjs` 会列出还没替换的位置。
export const TERMS = {
  account: "账号接入",
  profile: "主播画像",
  prep: "播前准备",
  live: "实时陪跑",
  review: "播后复盘",
  assistant: "播伴AI助理",
  optional: "可选",
  // 陪跑状态只用两种
  liveRunning: "陪跑中",
  liveStopped: "已停止",
  liveStop: "停止陪跑",
  // 画像默认直接保存，不再出现「AI 草稿 / 待确认」
  profileSaved: (revision: number) => `已保存（第 ${revision} 版）`,
  profileEdit: "修改",
  // 不再出现的叫法在 term-scan.mjs 的 BANNED 里。
  product: "播伴AI",
  assistantShort: "助理",
  tonightPlan: "今晚方案",
  startLive: "开始陪跑",
  goLive: "去陪跑页",
  profileStages: ["基础版", "第一版", "已完成"],
  oneLiner: "一句话人设",
  addAccount: "添加账号",
  connectDouyin: "连接抖音",
  localData: "这台设备上的资料",
  reset: "清空全部资料，重新开始",
  refresh: "刷新",
  retry: "再试一次",
} as const;

// 旧叫法 → 应改成的术语。只做提示，不在运行时替换。
export const DEPRECATED_TERMS: Record<string, string> = {
  "人设档案": TERMS.profile,
  "画像校准向导": `${TERMS.profile}（找${TERMS.assistant}修改）`,
  "确认画像": `${TERMS.profile}已自动保存`,
  "接收中": TERMS.liveRunning,
  "接收已结束": TERMS.liveStopped,
  "本次接收已停止": TERMS.liveStopped,
  "停止接收": TERMS.liveStop,
};
