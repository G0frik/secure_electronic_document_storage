// Login brute force from one IP: wrong passwords for a real account.
import http from 'k6/http';
import { BASE, COMMON, TIMEOUT, arrival, csrfToken } from './lib.js';

export const options = {
  ...COMMON,
  scenarios: { brute: arrival(Number(__ENV.RATE || 20), __ENV.DURATION || '60s') },
};

let token = null;

export default function () {
  // One CSRF token per VU session; a failed fetch (e.g. 429) is retried next iteration.
  if (!token) {
    try { token = csrfToken(); } catch (e) { return; }
  }
  http.post(`${BASE}/api/auth/login`,
    JSON.stringify({ email: __ENV.EMAIL, password: `wrong-${__VU}-${__ITER}-password` }),
    { timeout: TIMEOUT, tags: { name: 'brute' },
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token } });
}
