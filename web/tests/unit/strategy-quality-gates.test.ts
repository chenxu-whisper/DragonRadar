import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import ts from 'typescript';
import { expect, it } from 'vitest';

const root = resolve('src');
function source(path: string) {
  return ts.createSourceFile(path, readFileSync(path, 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
}
function gate(file: string, name: string, flags: string) {
  const ast = source(resolve(root, file));
  let condition: ts.Expression | undefined;
  function visit(node: ts.Node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(ast) === name
      && node.initializer && ts.isConditionalExpression(node.initializer)) condition = node.initializer.condition;
    ts.forEachChild(node, visit);
  }
  visit(ast);
  if (!condition) return false;
  const env = Object.fromEntries(['RESET_WORKBENCH', 'PUBLIC_SHARING', 'PRIVATE_REVIEW', 'PRIVATE_AI']
    .map((key, index) => [`VITE_${key}`, flags[index]]));
  const expression = condition.getText(ast).replaceAll('import.meta.env', 'env');
  return new Function('env', `return ${expression}`)(env);
}
function staticGraph(file: string, seen = new Set<string>()): string {
  if (seen.has(file)) return '';
  seen.add(file);
  const ast = source(file);
  let text = ast.text;
  for (const node of ast.statements) {
    if (!ts.isImportDeclaration(node) || node.importClause?.isTypeOnly) continue;
    const path = (node.moduleSpecifier as ts.StringLiteral).text;
    if (!path.startsWith('.') || path.endsWith('.css')) continue;
    const target = resolve(dirname(file), path);
    for (const suffix of ['.ts', '.tsx']) {
      try { text += staticGraph(target + suffix, seen); break; } catch { /* Try TSX. */ }
    }
  }
  return text;
}
it.each(['0000', '1000', '1100', '1111'])('Q1 excludes owner controls from non-owner variant %s', flags => {
  expect(gate('pages/Strategies.tsx', 'OwnerControls', flags)).toBe(false);
});
it('Q1 keeps owner 1011 and local watch in Reset 1000', () => {
  expect(gate('pages/Strategies.tsx', 'OwnerControls', '1011')).toBe(true);
  expect(gate('pages/Strategies.tsx', 'LocalWatchButton', '1000')).toBe(true);
});
it('Q1 AI editor has its own private AI and non-sharing compile gate', () => {
  expect(gate('features/strategies/OwnerControls.tsx', 'AIEditor', '1011')).toBe(true);
  expect(gate('features/strategies/OwnerControls.tsx', 'AIEditor', '1010')).toBe(false);
  expect(gate('features/strategies/OwnerControls.tsx', 'AIEditor', '1111')).toBe(false);
});
it('Q1 owner static dependency graph has no AI transport endpoint', () => {
  expect(/\/api\/ai\/|AI_PATH/.test(staticGraph(resolve(root, 'features/strategies/OwnerControls.tsx')))).toBe(false);
});
