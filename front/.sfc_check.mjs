import { readFileSync } from 'node:fs';
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc';

const file = process.argv[2];
const src = readFileSync(file, 'utf8');
const { descriptor, errors } = parse(src, { filename: file });
if (errors.length) {
  console.error('PARSE ERRORS', errors);
  process.exit(1);
}
if (descriptor.scriptSetup || descriptor.script) {
  const s = compileScript(descriptor, { id: 'x' });
  console.log('script OK, top-level bindings:', Object.keys(s.bindings || {}).length);
}
if (descriptor.template) {
  const r = compileTemplate({
    source: descriptor.template.content,
    filename: file,
    id: 'x',
  });
  if (r.errors && r.errors.length) {
    console.error('TEMPLATE ERRORS', r.errors);
    process.exit(1);
  }
  console.log('template OK');
}
console.log('SFC OK:', file);
