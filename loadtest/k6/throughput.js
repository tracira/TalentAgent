// Throughput goal (G3): the highest rate that keeps p95 < 100 ms and errors < 0.1%.
// One step per rate. Candidates are asked for with a Zipf distribution, as real traffic repeats
// itself, and jobs are edited about once a second, so the cache has to be invalidated as it goes.
// Only the job's URL changes, which invalidates like any edit but leaves the ranking data alone.
// Run it once with the cache off and once with it on; nothing else changes.
import http from 'k6/http';

import {
  arrival,
  BASE,
  candidates,
  COMMON_OPTIONS,
  getMatches,
  seconds,
  summary,
  token,
} from './lib.js';

const RATES = (__ENV.RATES || '100,200,300,400,600,800,1000,1200,1500,2000').split(',').map(Number);
const WARMUP = seconds(__ENV.WARMUP || '2m');
const HOLD = seconds(__ENV.HOLD || '2m');
const GAP = 10;
const ZIPF_S = Number(__ENV.ZIPF_S || 1.0);
const WRITES = Number(__ENV.WRITES_PER_S || 1);
const JOBS = Number(__ENV.JOBS || 19859);

const scenarios = { warmup: arrival(RATES[0], `${WARMUP}s`, '0s', { step: 'warmup' }) };
const thresholds = {};
RATES.forEach((rate, i) => {
  const start = WARMUP + GAP + i * (HOLD + GAP);
  scenarios[`r${rate}`] = arrival(rate, `${HOLD}s`, `${start}s`, { step: `${rate}` });
  thresholds[`http_req_duration{step:${rate}}`] = ['p(95)<100'];
  thresholds[`http_req_failed{step:${rate}}`] = ['rate<0.001'];
  thresholds[`http_reqs{step:${rate}}`] = ['count>=0'];
  thresholds[`cache_hit{step:${rate}}`] = ['rate>=0'];
  thresholds[`cache_stale{step:${rate}}`] = ['rate>=0'];
  thresholds[`dropped_iterations{scenario:r${rate}}`] = ['count==0'];
});
if (WRITES > 0) {
  const total = WARMUP + GAP + RATES.length * (HOLD + GAP);
  scenarios.writes = arrival(WRITES, `${total}s`, '0s', { step: 'writes' }, 'write');
  thresholds['http_req_failed{step:writes}'] = ['rate<0.01'];
}

export const options = { ...COMMON_OPTIONS, scenarios, thresholds };

// Which candidates are popular is a fixed shuffle, so every run asks for the same ones.
const weights = new Float64Array(candidates.length);
let total = 0;
for (let rank = 0; rank < candidates.length; rank++) {
  total += 1 / Math.pow(rank + 1, ZIPF_S);
  weights[rank] = total;
}

function popular() {
  const wanted = Math.random() * total;
  let low = 0;
  let high = weights.length - 1;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (weights[middle] < wanted) low = middle + 1;
    else high = middle;
  }
  // The ids are hashes already, so their order is as good as shuffled.
  return candidates[low];
}

export function setup() {
  return { auth: `Bearer ${token()}`, admin: `Bearer ${token('bench-admin', true)}` };
}

export function match({ auth }) {
  getMatches(popular(), auth);
}

export function write({ admin }) {
  const job = 1 + Math.floor(Math.random() * JOBS);
  http.patch(
    `${BASE}/v1/jobs/${job}`,
    JSON.stringify({ url: `https://example.com/jobs/${job}?edit=${Date.now()}` }),
    { headers: { Authorization: admin, 'Content-Type': 'application/json' }, tags: { name: 'job_write' } },
  );
}

export const handleSummary = summary;
