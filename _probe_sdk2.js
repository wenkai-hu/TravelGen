const path = require('node:path');
const fs = require('node:fs');
const anchor = process.env.DSH_INSTALL_DIR;
const mcpClient = path.join(anchor, 'node_modules', '@deepseek-ai', 'dsh-mcp-client');
function resolveFrom(name, from) {
  try {
    return require.resolve(name + '/package.json', { paths: [from] });
  } catch {
    return null;
  }
}
for (const name of ['@modelcontextprotocol/node', '@modelcontextprotocol/client']) {
  const pkg = resolveFrom(name, mcpClient);
  console.log('RESOLVE', name, '=>', pkg || 'missing');
  if (!pkg) continue;
  const dir = path.dirname(pkg);
  const p = JSON.parse(fs.readFileSync(pkg, 'utf8'));
  console.log(' version', p.version);
  const readme = path.join(dir, 'README.md');
  if (fs.existsSync(readme)) {
    const text = fs.readFileSync(readme, 'utf8');
    for (const term of ['Windows', 'spawn', 'cross-spawn', 'cmd.exe', 'npx']) {
      const hit = text.indexOf(term);
      console.log('  README', term, hit >= 0 ? 'FOUND' : 'absent');
      if (hit >= 0) console.log('   CTX', text.slice(Math.max(0, hit - 160), hit + 260).replace(/\s+/g, ' '));
    }
  } else {
    console.log('  no README');
  }
  const libDir = path.join(dir, 'lib');
  if (fs.existsSync(libDir)) {
    console.log('  lib files', fs.readdirSync(libDir).slice(0, 40).join(','));
  }
}
