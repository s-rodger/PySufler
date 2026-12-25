export interface NativeBridge {
  bootstrap: (callback: (json: string) => void) => void
  dispatch: (action: string, payload: string, callback?: (json: string) => void) => void
  changed: { connect: (callback: (json: string) => void) => void }
}

declare global {
  interface Window {
    qt?: { webChannelTransport: unknown }
    QWebChannel?: new (transport: unknown, ready: (channel: { objects: { backend: NativeBridge } }) => void) => unknown
    __pysufler?: { dispatch: (action: string, payload?: object) => void; ready: boolean }
  }
}

export function connectNative(ready: (bridge: NativeBridge) => void): boolean {
  if (!window.qt || !window.QWebChannel) return false
  new window.QWebChannel(window.qt.webChannelTransport, channel => ready(channel.objects.backend))
  return true
}
