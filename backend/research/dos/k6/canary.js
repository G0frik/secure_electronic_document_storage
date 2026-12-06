// The legitimate user: lists its files and downloads one, 2 iterations per second.
import http from 'k6/http';
import { BASE, COMMON, TIMEOUT, arrival, login, useSession } from './lib.js';

export const options = {
  ...COMMON,
  scenarios: { canary: arrival(Number(__ENV.RATE || 2), __ENV.DURATION || '100s', { maxVUs: 100 }) },
};

export function setup() {
  const session = login(__ENV.EMAIL, __ENV.PASSWORD);
  const r = http.get(`${BASE}/api/files?per_page=1`, { responseType: 'text', timeout: TIMEOUT });
  const items = r.json('items');
  if (!items || items.length === 0) throw new Error('canary user has no file: run the seed step');
  return { session, fileId: items[0].id };
}

export default function (data) {
  useSession(data.session);
  http.get(`${BASE}/api/files`, { timeout: TIMEOUT, tags: { name: 'list' } });
  http.get(`${BASE}/api/files/${data.fileId}/download`, { timeout: TIMEOUT, tags: { name: 'download' } });
}
