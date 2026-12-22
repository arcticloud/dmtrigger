import { BASE } from './base'

const DEMO = 'https://example.com/demo/'

/** Address to show a picture from. The pictures of `dmtrigger demo` come with the panel, so the demo works without internet. */
export const pictureSrc = (url: string): string => url.startsWith(DEMO) ? `${BASE}demo/${url.slice(DEMO.length)}` : url
