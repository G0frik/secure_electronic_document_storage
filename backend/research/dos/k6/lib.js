// Shared helpers for the load-test scripts. TARGET is the TLS entry point on the
// compose network (nginx or the keepalived VIP); the certificate is self-signed.
import http from 'k6/http';

export const BASE = __ENV.TARGET || 'https://nginx:8443';
export const TIMEOUT = __ENV.TIMEOUT || '5s';
const TEXT = { responseType: 'text', timeout: TIMEOUT };

export function csrfToken() {
  const r = http.get(`${BASE}/api/auth/csrf`, TEXT);
  if (r.status !== 200) throw new Error(`csrf: ${r.status}`);
  return r.json('csrf_token');
}

// Logs in and returns the session cookies, so setup() can hand them to every VU.
export function login(email, password) {
  const token = csrfToken();
  const r = http.post(`${BASE}/api/auth/login`, JSON.stringify({ email, password }), {
    ...TEXT,
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token },
  });
  if (r.status !== 200 || r.json('requires_totp')) throw new Error(`login ${email}: ${r.status} ${r.body}`);
  return { cookies: http.cookieJar().cookiesForURL(BASE), csrf: token };
}

let loaded = false;
// Cookie jars are per VU: put the setup() session into this VU's jar once.
export function useSession(session) {
  if (loaded || !session) return;
  const jar = http.cookieJar();
  for (const [name, values] of Object.entries(session.cookies)) jar.set(BASE, name, values[0]);
  loaded = true;
}

// Many VUs, because a stalled server holds each one for up to TIMEOUT.
export function arrival(rate, duration, extra = {}) {
  const maxVUs = Number(__ENV.MAX_VUS || 1000);
  return {
    executor: 'constant-arrival-rate',
    rate,
    timeUnit: '1s',
    duration,
    preAllocatedVUs: Math.min(maxVUs, Math.max(5, rate * 2)),
    maxVUs,
    ...extra,
  };
}

export const COMMON = {
  insecureSkipTLSVerify: true,
  noCookiesReset: true, // k6 empties the jar after every iteration by default: keep the session

  discardResponseBodies: true,
  setupTimeout: '120s',
  summaryTrendStats: ['avg', 'med', 'p(95)', 'p(99)', 'max'],
};
