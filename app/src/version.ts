declare const __APP_VERSION__: string | undefined;

/** Application version injected from app/package.json at build time. */
export const APP_VERSION = typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '0.1.0';
