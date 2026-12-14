// Settings shared by the service worker, popup and options page.
export const DEFAULT_SERVER = 'http://localhost:8000';

export async function getServer() {
  const { server } = await chrome.storage.sync.get({ server: DEFAULT_SERVER });
  return server.replace(/\/+$/, '');
}
