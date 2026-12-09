import type {MetadataRoute} from 'next';

// Lets students add KnightLyfe to their home screen. On iPhone, push notifications only work from there.
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: 'KnightLyfe',
    short_name: 'KnightLyfe',
    description: 'Discover Rutgers–New Brunswick clubs and events, with plain-language search and explained recommendations. An independent student project.',
    start_url: '/',
    display: 'standalone',
    background_color: '#ffffff',
    theme_color: '#ffffff',
    icons: [
      {src: '/icons/icon-192.png', sizes: '192x192', type: 'image/png', purpose: 'any'},
      {src: '/icons/icon-512.png', sizes: '512x512', type: 'image/png', purpose: 'any'},
    ],
  };
}
