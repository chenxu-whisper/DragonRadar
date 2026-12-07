import { afterEach, expect, it, vi } from 'vitest';
import { createPolling } from '../../src/features/monitoring/polling';

afterEach(() => vi.useRealTimers());
it('aborts hidden work and discards late completion after resume or disposal', async () => {
  vi.useFakeTimers();
  const resolvers: ((value: string) => void)[] = [];
  const signals: AbortSignal[] = [];
  const values: string[] = [];
  const poll = createPolling({
    interval: 30000,
    load: signal => { signals.push(signal); return new Promise<string>(resolve => resolvers.push(resolve)); },
    accept: value => values.push(value), reject: () => {},
  });
  poll.resume();
  poll.pause();
  expect(signals[0].aborted).toBe(true);
  poll.resume();
  resolvers[0]('late');
  resolvers[1]('current');
  await vi.advanceTimersByTimeAsync(0);
  expect(values).toEqual(['current']);
  await vi.advanceTimersByTimeAsync(30000);
  expect(signals).toHaveLength(3);
  poll.dispose();
  resolvers[2]('disposed');
  await vi.advanceTimersByTimeAsync(90000);
  expect(values).toEqual(['current']);
});
it('backs off failures, resets after success, and never overlaps requests', async () => {
  vi.useFakeTimers();
  const load = vi.fn().mockRejectedValueOnce(new Error('outage')).mockRejectedValueOnce(new Error('outage')).mockResolvedValue('ok');
  const reject = vi.fn();
  const poll = createPolling({ interval: 30000, load, accept: () => {}, reject });
  poll.resume();
  await vi.advanceTimersByTimeAsync(0);
  expect(reject).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(59999);
  expect(load).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(load).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(120000);
  expect(load).toHaveBeenCalledTimes(3);
  await vi.advanceTimersByTimeAsync(30000);
  expect(load).toHaveBeenCalledTimes(4);
  poll.dispose();
});
it('historical mode loads once and overseas uses a 300-second cadence', async () => {
  vi.useFakeTimers();
  const historyLoad = vi.fn().mockResolvedValue('archive');
  const history = createPolling({ interval: null, load: historyLoad, accept: () => {}, reject: () => {} });
  const load = vi.fn().mockResolvedValue('overseas');
  const overseas = createPolling({ interval: 300000, load, accept: () => {}, reject: () => {} });
  history.resume(); overseas.resume();
  await vi.advanceTimersByTimeAsync(299999);
  expect(load).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(load).toHaveBeenCalledTimes(2);
  expect(historyLoad).toHaveBeenCalledTimes(1);
  history.dispose(); overseas.dispose();
});
it('caps failure backoff and does not evade it through visibility toggles', async () => {
  vi.useFakeTimers();
  const load = vi.fn().mockRejectedValue(new Error('outage'));
  const poll = createPolling({ interval: 30000, load, accept: () => {}, reject: () => {} });
  poll.resume();
  await vi.advanceTimersByTimeAsync(0);
  for (const delay of [60000, 120000, 240000, 480000, 960000]) await vi.advanceTimersByTimeAsync(delay);
  expect(load).toHaveBeenCalledTimes(6);
  poll.pause(); poll.resume();
  await vi.advanceTimersByTimeAsync(959999);
  expect(load).toHaveBeenCalledTimes(6);
  await vi.advanceTimersByTimeAsync(1);
  expect(load).toHaveBeenCalledTimes(7);
  poll.dispose();
});
it('never starts a second request while the first is unresolved', async () => {
  vi.useFakeTimers();
  let resolve: (value: string) => void = () => {};
  const load = vi.fn(() => new Promise<string>(done => { resolve = done; }));
  const poll = createPolling({ interval: 30000, load, accept: () => {}, reject: () => {} });
  poll.resume(); poll.resume();
  await vi.advanceTimersByTimeAsync(300000);
  expect(load).toHaveBeenCalledTimes(1);
  resolve('done');
  await vi.advanceTimersByTimeAsync(30000);
  expect(load).toHaveBeenCalledTimes(2);
  poll.dispose();
});
