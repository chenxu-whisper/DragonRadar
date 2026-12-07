export function createPolling<T>(options: {
  interval: number | null; load: (signal: AbortSignal) => Promise<T>;
  accept: (value: T) => void; reject: (error: unknown) => void;
}) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | undefined;
  let generation = 0, failures = 0, due = 0;
  let active = false, disposed = false, settledOnce = false;
  const run = async () => {
    if (!active || disposed) return;
    const current = ++generation;
    controller = new AbortController();
    try {
      const value = await options.load(controller.signal);
      if (current !== generation || !active || disposed) return;
      failures = 0; settledOnce = true; options.accept(value);
    } catch (error) {
      if (current !== generation || !active || disposed) return;
      failures = Math.min(failures + 1, 5); options.reject(error);
    }
    if (current !== generation || !active || disposed) return;
    controller = undefined;
    if (options.interval !== null) {
      const delay = options.interval * 2 ** failures;
      due = Date.now() + delay;
      timer = setTimeout(() => { void run(); }, delay);
    }
  };
  const pause = () => {
    active = false; ++generation; clearTimeout(timer); controller?.abort(); controller = undefined;
  };
  return {
    pause,
    resume() {
      if (disposed || active || (options.interval === null && settledOnce)) return;
      active = true;
      if (due > Date.now()) timer = setTimeout(() => { void run(); }, due - Date.now());
      else void run();
    },
    dispose() { disposed = true; pause(); },
  };
}
