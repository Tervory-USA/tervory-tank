import securityHeaders from "./security-headers.json";

// The pinned meshopt/Basis decoders compile WebAssembly. Keep this exception on
// the model editor document only; it does not permit JavaScript eval or new origins.
export const modelPreviewPolicy = securityHeaders["Content-Security-Policy"].replace(
  "script-src 'self'", "script-src 'self' 'wasm-unsafe-eval'",
);
export const isModelPreviewPage = (pathname: string) => /^\/rig\/admin\/three-d\/?$/.test(pathname);
