import type { NextConfig } from 'next';
const config: NextConfig = {
  poweredByHeader: false,
  async headers() {
    return [
      {
        // The service worker must never be cached, so a deploy reaches installed apps at once.
        source: '/sw.js',
        headers: [
          {key: 'Content-Type', value: 'application/javascript; charset=utf-8'},
          {key: 'Cache-Control', value: 'no-cache, no-store, must-revalidate'},
          {key: 'Content-Security-Policy', value: "default-src 'self'; script-src 'self'"},
        ],
      },
    ];
  },
};
export default config;
