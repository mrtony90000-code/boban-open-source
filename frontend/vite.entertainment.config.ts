import {createHash} from "node:crypto";
import {readdirSync, readFileSync, statSync, writeFileSync} from "node:fs";
import {join} from "node:path";
import {brotliCompressSync, constants, gzipSync} from "node:zlib";
import {defineConfig, type Plugin} from "vite";
import react from "@vitejs/plugin-react";

/* 第四批 F 线 A1（秒开）：
   - 预压缩：每个可压缩文件旁边写 .br / .gz，后端按 Accept-Encoding 直接发，零 CPU。
   - version.json：页面轮询它判断「有新版本，点击刷新」；构建号同时注入到 JS。
   - 样式表不阻塞首屏骨架：入口 CSS 改为 preload，main.tsx 等它到位再渲染。 */
const OUT = "dist-entertainment";
const COMPRESSIBLE = /\.(js|mjs|css|html|json|svg|map|txt|ico)$/;
const buildId = process.env.BOBAN_BUILD_ID || createHash("sha256").update(String(Date.now()) + Math.random()).digest("hex").slice(0, 12);

function walk(dir: string): string[] {
 return readdirSync(dir).flatMap(name => {
  const path = join(dir, name);
  return statSync(path).isDirectory() ? walk(path) : [path];
 });
}

function bobanStatic(): Plugin {
 let outDir = OUT;
 return {
  name: "boban-static",
  apply: "build",
  configResolved(config) {outDir = config.build.outDir;},
  transformIndexHtml: {
   order: "post",
   handler(html) {
    // <link rel="stylesheet" crossorigin href="/assets/x.css"> → non-blocking preload; the skeleton
    // (inline styles) paints immediately and main.tsx waits for [data-app-css] before rendering.
    return html.replace(/<link rel="stylesheet"([^>]*?)href="([^"]+\.css)"([^>]*)>/g,
     (_all, before, href, after) => `<link rel="preload" as="style"${before}href="${href}"${after} data-app-css onload="this.onload=null;this.rel='stylesheet'"><noscript><link rel="stylesheet" href="${href}"></noscript>`);
   },
  },
  closeBundle() {
   writeFileSync(join(outDir, "version.json"), JSON.stringify({build: buildId}) + "\n");
   for (const file of walk(outDir)) {
    if (!COMPRESSIBLE.test(file) || file.endsWith(".map")) continue;
    const data = readFileSync(file);
    if (data.length < 1024) continue;
    writeFileSync(file + ".gz", gzipSync(data, {level: 9}));
    writeFileSync(file + ".br", brotliCompressSync(data, {params: {[constants.BROTLI_PARAM_QUALITY]: 11, [constants.BROTLI_PARAM_SIZE_HINT]: data.length}}));
   }
  },
 };
}

export default defineConfig({
 plugins: [react(), bobanStatic()],
 define: {__BOBAN_BUILD__: JSON.stringify(buildId)},
 build: {
  outDir: OUT,
  rolldownOptions: {
   input: "entertainment.html",
   output: {
    // React 本体单独成块：发新版时它的文件名不变，老用户只需下载改动的业务代码。
    codeSplitting: {groups: [{name: "vendor-react", test: /node_modules[\\/](react|react-dom|scheduler)[\\/]/, priority: 20}]},
   },
  },
 },
});
