// Capacity ramp: the flood request at rising rates, one plateau per rate (scenario
// r_<rate>). The canary runs next to it; analyze.py finds where the canary degrades.
import http from 'k6/http';
import { BASE, COMMON, TIMEOUT, arrival, login, useSession } from './lib.js';

const RATES = (__ENV.RATES || '25,50,100,200,400,800').split(',').map(Number);
const STEP = Number(__ENV.STEP_SECONDS || 20);

const scenarios = {};
RATES.forEach((rate, i) => {
  scenarios[`r_${rate}`] = arrival(rate, `${STEP}s`, { startTime: `${i * STEP}s`, gracefulStop: '0s' });
});

export const options = { ...COMMON, scenarios };

export function setup() {
  return { session: login(__ENV.EMAIL, __ENV.PASSWORD) };
}

export default function (data) {
  useSession(data.session);
  http.get(`${BASE}/api/files`, { timeout: TIMEOUT, tags: { name: 'flood' } });
}
