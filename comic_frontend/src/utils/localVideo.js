import { getNavigator } from '@/runtime/browser'
import { toBackendUrl } from '@/utils/url'

export function localPlaybackUrl(src) {
  const url = toBackendUrl(src) || src
  const nav = getNavigator()
  // iPadOS Safari can present a desktop Macintosh user agent.
  const ipad = /iPad/i.test(nav?.userAgent) ||
    (nav?.platform === 'MacIntel' && nav.maxTouchPoints > 1)
  if (!ipad || !/^\/(?:api\/)?v1\/video\/local-stream\//.test(src)) return url
  return url + (url.includes('?') ? '&' : '?') + 'compat=hvc1'
}
