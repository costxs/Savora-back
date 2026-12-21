// Compara o formato do JSON de dois backends (nomes e tipos dos campos), com os dados
// criados por api-smoke.mjs. Use SOMENTE contra bancos descartáveis.
// Uso: OLD_BASE=http://127.0.0.1:3901 NEW_BASE=http://127.0.0.1:3902 node tests/api-parity.mjs
const OLD = process.env.OLD_BASE, NEW = process.env.NEW_BASE;
if (!OLD || !NEW) throw new Error('Defina OLD_BASE e NEW_BASE.');

const login = async (base) => {
  const r = await fetch(`${base}/login`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ restaurantSlug: 'rest-a', username: 'dono', password: 'senha-forte-1' }),
  });
  return r.json();
};

// Reduz um valor ao seu formato. Números inteiros e decimais contam como "number".
const shape = (v) => {
  if (v === null) return 'null';
  if (Array.isArray(v)) return v.length ? [shape(v[0])] : [];
  if (typeof v === 'object') return Object.fromEntries(Object.keys(v).sort().map((k) => [k, shape(v[k])]));
  if (typeof v === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/.test(v)) return 'date';
  return typeof v;
};

const diff = (a, b, path = '') => {
  if (JSON.stringify(a) === JSON.stringify(b)) return [];
  if (Array.isArray(a) && Array.isArray(b)) return a.length && b.length ? diff(a[0], b[0], `${path}[]`) : [];
  if (a && b && typeof a === 'object' && typeof b === 'object') {
    return [...new Set([...Object.keys(a), ...Object.keys(b)])].flatMap((k) =>
      !(k in a) ? [`${path}.${k}: só no novo`] : !(k in b) ? [`${path}.${k}: só no antigo`] : diff(a[k], b[k], `${path}.${k}`));
  }
  // null de um lado e valor do outro é dado diferente, não formato diferente.
  if (a === 'null' || b === 'null') return [];
  return [`${path}: ${JSON.stringify(a)} != ${JSON.stringify(b)}`];
};

const [o, n] = await Promise.all([login(OLD), login(NEW)]);
const rid = { old: o.user.restaurantId, new: n.user.restaurantId };
const paths = [
  '/products', '/categories', '/payments', '/shifts', '/orders/open', '/kitchen/orders', '/cashier/status',
  '/cashier/history', '/cashier/tips', '/cashier/active-sales', '/financial/kpi', '/financial/evolution',
  '/financial/dre', '/financial/payables', '/users/:rid',
];
let problems = 0;
for (const p of paths) {
  const get = (base, token, id) => fetch(base + p.replace(':rid', id), { headers: { Authorization: `Bearer ${token}` } })
    .then(async (r) => ({ status: r.status, body: await r.json() }));
  const [a, b] = await Promise.all([get(OLD, o.token, rid.old), get(NEW, n.token, rid.new)]);
  const found = a.status !== b.status ? [`status ${a.status} != ${b.status}`] : diff(shape(a.body), shape(b.body));
  if (found.length) { problems++; console.log(`DIFERENTE ${p}\n  ${found.join('\n  ')}`); }
  else console.log(`igual     ${p}`);
}
console.log(problems ? `RESULTADO: ${problems} rota(s) com formato diferente` : 'RESULTADO: formatos idênticos');
process.exit(problems ? 1 : 0);
