// Deterministic hook lifecycle for Node-only logic tests, not a DOM renderer.
export class HookScope {
  slots: any[] = [];
  cursor = 0;
  pending: (() => void)[] = [];
  render<T>(fn: () => T): T {
    active = this;
    this.cursor = 0;
    try { return fn(); } finally { active = undefined; }
  }
  flush() { this.pending.splice(0).forEach(effect => effect()); }
  dispose() { this.slots.forEach(slot => slot?.cleanup?.()); }
}
let active: HookScope | undefined;
export function useState(initial?: any) {
  const scope = active!, index = scope.cursor++;
  if (!(index in scope.slots)) scope.slots[index] = typeof initial === 'function' ? initial() : initial;
  return [scope.slots[index], (next: any) => {
    scope.slots[index] = typeof next === 'function' ? next(scope.slots[index]) : next;
  }];
}
export function useRef(current: any) {
  const scope = active!, index = scope.cursor++;
  return scope.slots[index] ??= { current };
}
export function useEffect(effect: () => void | (() => void), deps?: unknown[]) {
  const scope = active!, index = scope.cursor++, previous = scope.slots[index];
  if (previous && deps && deps.every((value, i) => Object.is(value, previous.deps?.[i]))) return;
  scope.pending.push(() => {
    previous?.cleanup?.();
    scope.slots[index] = { deps, cleanup: effect() };
  });
}
export function elements(tree: any): any[] {
  if (!tree || typeof tree !== 'object') return [];
  if (Array.isArray(tree)) return tree.flatMap(elements);
  return [tree, ...elements(tree.props?.children)];
}
export function button(tree: any, text: string) {
  const found = elements(tree).find(node => node.type === 'button' && node.props.children === text);
  if (!found) throw new Error(`Button missing: ${text}`);
  return found.props;
}
