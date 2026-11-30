const path = require('node:path');
const fs = require('node:fs');
const anchor = process.env.DSH_INSTALL_DIR;
try {
  const pkg = require.resolve('@modelcontextprotocol/sdk/package.json', { paths: [anchor] });
  console.log('SDK_PKG', pkg);
  const dir = path.dirname(pkg);
  const version = JSON.parse(fs.readFileSync(pkg, 'utf8')).version;
  console.log('SDK_VERSION', version);
  const candidates = [
    path.join(dir, 'dist/esm/client/stdio.js'),
    path.join(dir, 'dist/cjs/client/stdio.js'),
  ];
  for (const file of candidates) {
    if (!fs.existsSync(file)) continue;
    const text = fs.readFileSync(file, 'utf8');
    console.log('FILE', file, 'SIZE', text.length);
    for (const term of ['spawn(', 'shell:', 'cross-spawn', 'cmd.exe', 'npx']) {
      const hit = text.indexOf(term);
      console.log(' TERM', term, hit >= 0 ? 'FOUND' : 'absent');
      if (hit >= 0) console.log('  CTX', text.slice(Math.max(0, hit - 120), hit + 220).replace(/\s+/g, ' '));
    }
  }
} catch (e) {
  console.log('FAIL', e.message);
}
