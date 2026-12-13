import { fileURLToPath } from "node:url";

export default {
  distDir: process.env.PROTOTYPE_NEXT_DIR || ".next",
  outputFileTracingRoot: fileURLToPath(new URL(".", import.meta.url)),
  // .data 是运行时产物（DWG、模板、索引、日志），不应进入构建追踪；
  // 其中的文件由服务进程以更高权限写入，构建进程遍历时会触发 EPERM。
  outputFileTracingExcludes: {
    "*": [".data/**"],
  },
  webpack(config, { dev, isServer }) {
    if (dev && !isServer) {
      config.module.rules.push({
        test: /[\\/]next[\\/]dist[\\/]compiled[\\/]mini-css-extract-plugin[\\/]hmr[\\/]hotModuleReplacement\.js$/,
        enforce: "pre",
        use: fileURLToPath(new URL("./webpack/css-hmr-guard.cjs", import.meta.url)),
      });
    }
    return config;
  },
};
