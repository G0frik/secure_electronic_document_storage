// HTTP flood from one source IP (one container). Logged in as its own account when
// EMAIL is set, so the requests reach the database like a stolen-account attacker.
import http from 'k6/http';
import { BASE, COMMON, TIMEOUT, arrival, login, useSession } from './lib.js';

const PATH = __ENV.PATH_ || '/api/files';

export const options = {
  ...COMMON,
  scenarios: { flood: arrival(Number(__ENV.RATE), __ENV.DURATION || '60s') },
};

export function setup() {
  return { session: __ENV.EMAIL ? login(__ENV.EMAIL, __ENV.PASSWORD) : null };
}

export default function (data) {
  useSession(data.session);
  http.get(`${BASE}${PATH}`, { timeout: TIMEOUT, tags: { name: 'flood' } });
}
