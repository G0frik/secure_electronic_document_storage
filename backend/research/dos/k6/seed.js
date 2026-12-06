// Gives the canary user one small file and waits until it downloads. Idempotent.
import http from 'k6/http';
import exec from 'k6/execution';
import { sleep } from 'k6';
import { BASE, login } from './lib.js';

export const options = { insecureSkipTLSVerify: true, iterations: 1, vus: 1 };

export default function () {
  const s = login(__ENV.EMAIL, __ENV.PASSWORD);
  const text = { responseType: 'text' };
  let items = http.get(`${BASE}/api/files?per_page=1`, text).json('items');
  if (items.length === 0) {
    const r = http.post(`${BASE}/api/files`,
      { file: http.file('Load-test file. Nothing sensitive here.\n', 'load-test.txt', 'text/plain') },
      { ...text, headers: { 'X-CSRF-Token': s.csrf } });
    if (r.status !== 201) exec.test.abort(`upload: ${r.status} ${r.body}`);
    items = [r.json()];
  }
  for (let i = 0; i < 60; i++) {
    const d = http.get(`${BASE}/api/files/${items[0].id}/download`);
    if (d.status === 200) { console.log(`seed ok: file ${items[0].id}`); return; }
    sleep(2);
  }
  exec.test.abort('file never became downloadable');
}
