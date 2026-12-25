// Latency goal (G2): 200 requests a second for 10 minutes with the cache off, random candidates.
// p95 <= 45 ms and errors < 0.1%.
import { arrival, candidates, COMMON_OPTIONS, getMatches, summary, token } from './lib.js';

const RATE = Number(__ENV.RATE || 200);
const WARMUP = __ENV.WARMUP || '2m';
const DURATION = __ENV.DURATION || '10m';

export const options = {
  ...COMMON_OPTIONS,
  scenarios: {
    warmup: arrival(RATE, WARMUP, '0s', { phase: 'warmup' }),
    measure: arrival(RATE, DURATION, WARMUP, { phase: 'measure' }),
  },
  thresholds: {
    'http_req_duration{phase:measure}': ['p(95)<=45'],
    'http_req_failed{phase:measure}': ['rate<0.001'],
    // Always true; a threshold is what puts a filtered series into the summary.
    'http_reqs{phase:measure}': ['count>=0'],
    'cache_hit{phase:measure}': ['rate>=0'],
    dropped_iterations: ['count==0'],
  },
};

export function setup() {
  return { auth: `Bearer ${token()}` };
}

export function match({ auth }) {
  getMatches(candidates[Math.floor(Math.random() * candidates.length)], auth);
}

export const handleSummary = summary;
