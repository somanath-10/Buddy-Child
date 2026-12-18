import { defineConfig } from "vite";

const gateway = new URL(process.env.BUDDY_WEB_API_ORIGIN ?? "http://127.0.0.1:8000");
if (gateway.protocol !== "http:" || gateway.hostname !== "127.0.0.1" ||
    gateway.pathname !== "/" || gateway.search || gateway.hash || gateway.username || gateway.password) {
  throw new Error("BUDDY_WEB_API_ORIGIN must be a local loopback HTTP origin");
}
const target = gateway.origin;
const proxy = { "^/api/v1(?:/|$)": { target, changeOrigin: false } };
const policy = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'";
const headers = {
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "X-Frame-Options": "DENY",
};
export default defineConfig({
  base: "./",
  server: { host: "127.0.0.1", proxy, headers },
  preview: { host: "127.0.0.1", proxy, headers: {
    ...headers,
    "Content-Security-Policy": `${policy}; frame-ancestors 'none'`,
    "Cache-Control": "no-store",
  } },
  plugins: [{
    name: "owner-console-built-policy",
    apply: "build",
    transformIndexHtml: () => [{
      tag: "meta",
      attrs: { "http-equiv": "Content-Security-Policy", content: policy },
      injectTo: "head-prepend",
    }],
  }],
});
