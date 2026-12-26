// What the two load scripts share. Run with loadtest/run.sh.
import crypto from 'k6/crypto';
import { SharedArray } from 'k6/data';
import encoding from 'k6/encoding';
import http from 'k6/http';
import { Rate } from 'k6/metrics';

export const BASE = __ENV.BASE_URL;
export const candidates = new SharedArray('candidates', () => JSON.parse(open(__ENV.CANDIDATES)));
const cacheHit = new Rate('cache_hit');
const cacheStale = new Rate('cache_stale'); // answered from before a job change

export const COMMON_OPTIONS = {
  insecureSkipTLSVerify: true, // the deployed stack signs its own certificate
  discardResponseBodies: true,
  summaryTrendStats: ['avg', 'med', 'p(95)', 'p(99)', 'max'],
};

// An HS256 token, as app/core/security.py expects it. 'bench' owns the synthetic candidates.
export function token(subject = 'bench', admin = false) {
  const encode = (value) => encoding.b64encode(JSON.stringify(value), 'rawurl');
  const now = Math.floor(Date.now() / 1000);
  const claims = {
    sub: subject,
    iss: 'talentagent',
    aud: 'talentagent-api',
    iat: now,
    exp: now + 4 * 3600,
  };
  if (admin) claims.role = 'admin';
  const body = `${encode({ alg: 'HS256', typ: 'JWT' })}.${encode(claims)}`;
  return `${body}.${crypto.hmac('sha256', __ENV.TA_JWT_SECRET, body, 'base64rawurl')}`;
}

// Requests start at a fixed rate whether or not the server keeps up, so a slow server cannot
// slow the test down and hide its own latency.
export function arrival(rate, duration, startTime, tags, exec = 'match') {
  return {
    executor: 'constant-arrival-rate',
    exec,
    rate,
    timeUnit: '1s',
    duration,
    startTime,
    // Enough that a slow moment is not reported as dropped requests while k6 starts more.
    preAllocatedVUs: Math.min(500, rate),
    maxVUs: 1000,
    gracefulStop: '5s',
    tags,
  };
}

export function getMatches(candidate, auth) {
  const response = http.get(`${BASE}/v1/candidates/${candidate}/matches`, {
    headers: { Authorization: auth },
    tags: { name: 'matches' },
  });
  cacheHit.add(response.headers['X-Cache'] === 'hit');
  cacheStale.add(response.headers['X-Cache'] === 'stale');
}

export function seconds(text) {
  const [, number, unit] = /^(\d+)(s|m)$/.exec(text);
  return Number(number) * (unit === 'm' ? 60 : 1);
}

// The whole summary as JSON for scripts/loadreport.py, and the thresholds on the terminal.
export function summary(data) {
  const lines = [];
  for (const [name, metric] of Object.entries(data.metrics)) {
    for (const [rule, result] of Object.entries(metric.thresholds || {})) {
      lines.push(`${result.ok ? 'ok  ' : 'FAIL'} ${name} ${rule}`);
    }
  }
  return {
    [__ENV.OUT || 'summary.json']: JSON.stringify(data),
    stdout: `${lines.sort().join('\n')}\n`,
  };
}
