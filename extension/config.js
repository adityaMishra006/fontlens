// Settings shared by the service worker, popup and options page.
export const DEFAULT_SERVER = 'https://fontlens-two.vercel.app';

export async function getServer() {
  const { server } = await chrome.storage.sync.get({ server: DEFAULT_SERVER });
  return server.replace(/\/+$/, '');
}
