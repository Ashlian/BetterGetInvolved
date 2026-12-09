import type { Metadata, Viewport } from 'next';
import {DM_Sans, Inter} from 'next/font/google';
import './globals.css';
import 'maplibre-gl/dist/maplibre-gl.css';
import {ThemeScript} from '@/components/theme';

// Used by the KnightLyfe wordmark only. Served from this site, so browsers never contact Google for it.
const dmSans = DM_Sans({subsets: ['latin'], weight: '600', variable: '--font-wordmark'});
// The app's text font where Apple's San Francisco isn't installed (Android, Linux): Inter is the closest
// match, so Android looks like iPhone instead of falling back to Roboto. Apple devices and Windows keep
// their own system fonts and never use it, and it's served from this site.
// Not preloaded, so devices that have their own font never download it.
const inter = Inter({subsets: ['latin'], variable: '--font-inter', display: 'swap', preload: false});

export const metadata: Metadata = {
  title: 'KnightLyfe — Find your people at Rutgers',
  description: 'Discover Rutgers–New Brunswick clubs and events, with plain-language search and explained recommendations. An independent student project.',
  // Google Search Console ownership check for the original clrub.vercel.app address (needed for the
  // OAuth consent screen's branding verification). Keep it: removing it un-verifies that site. A new
  // domain such as knightlyfe.vercel.app needs its own token from Search Console.
  verification: {google: '73vlsf8DGwlB-zVsPxe4eKlYXfUjIdkxOYUu2FykAao'},
};

export const viewport: Viewport = {
  viewportFit: 'cover',
  themeColor: '#ffffff',
};

export default function RootLayout({children}: Readonly<{children: React.ReactNode}>) {
  return <html lang="en" className={`${dmSans.variable} ${inter.variable}`} suppressHydrationWarning><body><ThemeScript/>{children}</body></html>;
}
