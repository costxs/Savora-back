// Teste de ponta a ponta da API. Use SOMENTE contra um banco descartável.
// Uso: API_BASE=http://127.0.0.1:3901 node tests/api-smoke.mjs
// Opcional: NODE_BASE=<url do backend antigo> verifica se os tokens dele valem no novo.
const B = process.env.API_BASE || 'http://127.0.0.1:3901';
const NODE_BASE = process.env.NODE_BASE;
let pass = 0, fail = 0;
const ok = (name, cond, extra = '') => { cond ? pass++ : (fail++, console.log('FALHOU:', name, extra)); };
const call = async (method, p, token, body, headers = {}) => {
  const r = await fetch(B + p, { method, headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}), ...headers }, body: body ? JSON.stringify(body) : undefined });
  let data = null; try { data = await r.json(); } catch {}
  return { s: r.status, d: data, h: r.headers };
};
const reg = (slug) => call('POST', '/restaurants', null, { restaurantName: slug, restaurantSlug: slug, ownerName: 'Dono', username: 'dono', password: 'senha-forte-1' });
const login = async (slug, username, password) => (await call('POST', '/login', null, { restaurantSlug: slug, username, password }));

let r = await reg('rest-a'); ok('registro A', r.s === 200, r.s); ok('registro sem senha na resposta', !JSON.stringify(r.d).includes('password'));
r = await reg('rest-b'); ok('registro B', r.s === 200);
ok('senha curta recusada', (await call('POST', '/restaurants', null, { restaurantName: 'x', restaurantSlug: 'rest-c', ownerName: 'x', username: 'x', password: '123' })).s === 400);

const a = (await login('rest-a', 'dono', 'senha-forte-1')).d, b = (await login('rest-b', 'dono', 'senha-forte-1')).d;
ok('login A', !!a.token); ok('login B', !!b.token);
ok('senha errada', (await login('rest-a', 'dono', 'errada')).s === 401);
for (const p of ['/products', '/orders/open', '/financial/kpi', '/cashier/history', '/users/1']) ok(`sem token ${p}`, (await call('GET', p)).s === 401);
ok('token forjado', (await call('GET', '/products', 'abc.def.ghi')).s === 401);
ok('rota admin removida', [403, 404].includes((await call('POST', '/admin/migrate-restaurant-data', a.token, { restaurantId: 1 })).s));

const catA = (await call('POST', '/categories', a.token, { name: 'Bebidas', kitchen: 'Bar' })).d;
const prodA = (await call('POST', '/products', a.token, { name: 'Suco', price: '10,50', cost: 2, categoryId: catA.id })).d;
ok('preço com vírgula', prodA.price === 10.5, prodA.price);
ok('B não usa categoria de A', (await call('POST', '/products', b.token, { name: 'X', price: 1, categoryId: catA.id })).s === 400);
ok('B não vê produtos de A', (await call('GET', `/products?rid=${a.user.restaurantId}`, b.token)).d.length === 0);
ok('B não edita produto de A', (await call('PUT', `/products/${prodA.id}`, b.token, { name: 'H', price: 1, categoryId: catA.id })).s === 404);
ok('B não apaga produto de A', (await call('DELETE', `/products/${prodA.id}`, b.token)).s === 404);
ok('B não lista usuários de A', (await call('GET', `/users/${a.user.restaurantId}`, b.token)).s === 404);

const w = await call('POST', '/users', a.token, { name: 'Gar', username: 'gar', password: 'senha-garcom', role: 'WAITER' }); ok('cria garçom', w.s === 200);
await call('POST', '/users', a.token, { name: 'Coz', username: 'coz', password: 'senha-cozinha', role: 'KITCHEN' });
const wt = (await login('rest-a', 'gar', 'senha-garcom')).d.token, kt = (await login('rest-a', 'coz', 'senha-cozinha')).d.token;
ok('garçom sem financeiro', (await call('GET', '/financial/kpi', wt)).s === 403);
ok('garçom não cria usuário', (await call('POST', '/users', wt, { name: 'H', username: 'h', password: 'senha-hacker', role: 'ADMIN' })).s === 403);
ok('garçom não altera preço', (await call('PUT', `/products/${prodA.id}`, wt, { name: 'H', price: 0, categoryId: catA.id })).s === 403);
ok('garçom não vê username', !('username' in (await call('GET', `/users/${a.user.restaurantId}`, wt)).d[0]));
ok('cozinha não abre caixa', (await call('POST', '/cashier/open', kt, { initialVal: 1 })).s === 403);

const openEvents = async (token) => {
  const ctrl = new AbortController();
  const res = await fetch(B + '/events', { headers: token ? { Authorization: `Bearer ${token}` } : {}, signal: ctrl.signal });
  const events = [];
  if (res.ok) (async () => {
    const reader = res.body.getReader(); const dec = new TextDecoder(); let buf = '';
    try {
      for (;;) {
        const { value, done } = await reader.read(); if (done) break;
        buf += dec.decode(value, { stream: true }); let i;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const data = buf.slice(0, i).split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trim()).join('');
          buf = buf.slice(i + 2); if (data) events.push(JSON.parse(data));
        }
      }
    } catch {}
  })();
  return { status: res.status, events, close: () => ctrl.abort() };
};
const evA = await openEvents(wt), evB = await openEvents(b.token);
// Backend sem /events responde 403 (política) ou 404.
const sse = ![403, 404].includes(evA.status);
if (sse) {
  ok('eventos exigem login', (await openEvents(null)).status === 401);
  ok('eventos A conectado', evA.status === 200); ok('eventos B conectado', evB.status === 200);
  const viaEvents = await call('POST', '/orders', wt, { tableNum: 9, items: [{ id: prodA.id, quantity: 1 }] });
  await new Promise((r) => setTimeout(r, 700));
  ok('A recebe evento do pedido', evA.events.some((e) => e.type === 'order' && e.orderId === viaEvents.d.id), JSON.stringify(evA.events));
  ok('A recebe pedido de impressão', evA.events.some((e) => e.type === 'print' && e.status === 'pending' && e.orderId === viaEvents.d.id));
  const ticket = evA.events.find((e) => e.type === 'print' && e.orderId === viaEvents.d.id);
  ok('evento já traz a comanda', ticket?.tableNum === 9 && ticket?.waiterName === 'Gar'
    && ticket?.items?.length === 1 && ticket.items[0].name === 'Suco' && ticket.items[0].quantity === 1, JSON.stringify(ticket));
  await call('POST', '/orders', wt, { tableNum: 9, items: [{ id: prodA.id, quantity: 3, observation: 'sem gelo' }] });
  await new Promise((r) => setTimeout(r, 500));
  const second = evA.events.filter((e) => e.type === 'print' && e.status === 'pending').at(-1);
  ok('comanda nova só com os itens novos', second?.items?.length === 1 && second.items[0].quantity === 3, JSON.stringify(second));
  ok('observação vai na comanda', second?.items?.[0]?.observation === 'sem gelo', JSON.stringify(second));
  const saved = (await call('GET', `/orders/${viaEvents.d.id}`, wt)).d.items;
  ok('observação gravada no pedido', saved.some((i) => i.quantity === 3 && i.observation === 'sem gelo') && saved.some((i) => i.quantity === 1 && i.observation === null), JSON.stringify(saved));
  await call('POST', '/print-requests', wt, { orderId: viaEvents.d.id, type: 'bill' });
  await new Promise((r) => setTimeout(r, 500));
  const bill = evA.events.find((e) => e.type === 'print' && e.status === 'pending_bill');
  ok('conta traz todos os itens da mesa', bill?.items?.reduce((n, i) => n + i.quantity, 0) === 4, JSON.stringify(bill));
  ok('conta traz a observação', bill?.items?.some((i) => i.observation === 'sem gelo'), JSON.stringify(bill));
  const before = evA.events.filter((e) => e.type === 'print').length;
  const multi = await call('POST', '/orders', wt, { tableNum: 8, items: [{ id: prodA.id, quantity: 1, observation: 'sem sal' }, { id: prodA.id, quantity: 2 }] });
  await new Promise((r) => setTimeout(r, 500));
  const prints = evA.events.filter((e) => e.type === 'print').slice(before);
  ok('vários itens, uma comanda', multi.s === 200 && multi.d.total === 31.5 && prints.length === 1 && prints[0].items.length === 2, JSON.stringify(prints));
  await call('DELETE', `/orders/${multi.d.id}`, a.token);
  ok('B não recebe eventos de A', evB.events.length === 0, JSON.stringify(evB.events));
  ok('tempo do servidor no cabeçalho', /app;dur=/.test((await call('GET', '/products', wt)).h.get('server-timing') || ''));
  await call('DELETE', `/orders/${viaEvents.d.id}`, a.token);
} else console.log('(backend sem /events: testes de tempo real pulados)');
evA.close(); evB.close();
if (NODE_BASE) {
  const r = await fetch(NODE_BASE + '/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ restaurantSlug: 'rest-a', username: 'dono', password: 'senha-forte-1' }) });
  const legacy = (await r.json()).token;
  ok('token do backend antigo vale no novo', (await call('GET', '/products', legacy)).s === 200);
}

const o = await call('POST', '/orders', wt, { tableNum: 5, total: 0.01, items: [{ id: prodA.id, quantity: 2, price: 0.01 }], skipPrint: true });
ok('pedido usa preço do banco', o.s === 200 && o.d.total === 21, JSON.stringify(o.d));
ok('quantidade negativa', (await call('POST', '/orders', wt, { tableNum: 5, items: [{ id: prodA.id, quantity: -5 }] })).s === 400);
ok('B não pede produto de A', (await call('POST', '/orders', b.token, { tableNum: 1, items: [{ id: prodA.id, quantity: 1 }] })).s === 400);
ok('B não lê pedido de A', (await call('GET', `/orders/${o.d.id}`, b.token)).s === 404);
ok('B não apaga pedido de A', (await call('DELETE', `/orders/${o.d.id}`, b.token)).s === 404);
ok('cozinha lista', (await call('GET', '/kitchen/orders', kt)).d.length === 1);
ok('status cozinha inválido', (await call('PATCH', `/kitchen/orders/${o.d.id}/status`, kt, { status: 'X' })).s === 400);
ok('status cozinha', (await call('PATCH', `/kitchen/orders/${o.d.id}/status`, kt, { status: 'READY' })).s === 200);
const pr = await call('POST', '/print-requests', wt, { orderId: o.d.id, type: 'bill' }); ok('pede conta', pr.s === 200);
ok('B não altera impressão de A', (await call('PATCH', `/print-requests/${pr.d.id}`, b.token, { status: 'printed' })).s === 404);
ok('marca impresso', (await call('PATCH', `/print-requests/${pr.d.id}`, wt, { status: 'printed' })).s === 200);

// App do garçom (só no backend novo, que tem /events).
if (sse) {
  ok('observação longa recusada', (await call('POST', '/orders', wt, { tableNum: 7, items: [{ id: prodA.id, quantity: 1, observation: 'x'.repeat(141) }] })).s === 400);
  await call('POST', '/users', a.token, { name: 'Gar2', username: 'gar2', password: 'senha-garcom2', role: 'WAITER' });
  const wt2 = (await login('rest-a', 'gar2', 'senha-garcom2')).d.token;
  const mine = (await call('POST', '/orders', wt, { tableNum: 7, items: [{ id: prodA.id, quantity: 2 }], skipPrint: true })).d;
  const item = (await call('GET', `/orders/${mine.id}`, wt)).d.items[0];
  ok('outro garçom não remove item', (await call('DELETE', `/orders/items/${item.id}`, wt2)).s === 403);
  ok('outro garçom não cancela pedido', (await call('DELETE', `/orders/${mine.id}`, wt2)).s === 403);
  ok('cozinha não remove item', (await call('DELETE', `/orders/items/${item.id}`, kt)).s === 403);
  ok('garçom remove item próprio', (await call('DELETE', `/orders/items/${item.id}`, wt)).s === 200);
  ok('total cai uma unidade', (await call('GET', `/orders/${mine.id}`, wt)).d.total === 10.5);
  ok('B não remove item de A', (await call('DELETE', `/orders/items/${item.id}`, b.token)).s === 404);
  ok('garçom cancela pedido próprio', (await call('DELETE', `/orders/${mine.id}`, wt)).s === 200);

  ok('troca de senha exige atual', (await call('POST', '/users/change-password', wt2, { currentPassword: 'errada-123', newPassword: 'nova-senha-1' })).s === 400);
  ok('troca de senha exige 8+', (await call('POST', '/users/change-password', wt2, { currentPassword: 'senha-garcom2', newPassword: '123' })).s === 400);
  ok('troca de senha', (await call('POST', '/users/change-password', wt2, { currentPassword: 'senha-garcom2', newPassword: 'nova-senha-1', userId: 1 })).s === 200);
  ok('senha nova vale', (await login('rest-a', 'gar2', 'nova-senha-1')).s === 200);
  ok('senha antiga não vale', (await login('rest-a', 'gar2', 'senha-garcom2')).s === 401);
  ok('dono não foi afetado', (await login('rest-a', 'dono', 'senha-forte-1')).s === 200);
  ok('troca de senha exige login', (await call('POST', '/users/change-password', null, { currentPassword: 'a', newPassword: 'nova-senha-2' })).s === 401);
}

const c = await call('POST', '/cashier/open', a.token, { initialVal: 100, operator: 'Dono' }); ok('abre caixa', c.s === 200);
ok('B abre o próprio caixa', (await call('POST', '/cashier/open', b.token, { initialVal: 5 })).s === 200);
ok('B não fecha caixa de A', (await call('POST', '/cashier/close', b.token, { cashierId: c.d.id, finalVal: 0 })).s === 404);
ok('pagamento negativo', (await call('POST', '/orders/pay', wt, { tableNum: 5, paidCash: -10 })).s === 400);
const pay = await call('POST', '/orders/pay', wt, { tableNum: 5, paidPix: 21 }); ok('paga mesa', pay.s === 200 && pay.d.isFullyPaid === true, JSON.stringify(pay.d));
ok('venda concluída não apaga', (await call('DELETE', `/orders/${o.d.id}`, a.token)).s === 409);
ok('KPI A', (await call('GET', '/financial/kpi', a.token)).d.revenue === 21);
ok('KPI B isolado', (await call('GET', '/financial/kpi', b.token)).d.revenue === 0);
await call('POST', '/financial/payables', a.token, { description: 'Luz', amount: 5, dueDate: '2026-12-01' });
ok('despesa isolada', (await call('GET', '/financial/payables', b.token)).d.length === 0);
ok('relatório caixa', (await call('GET', `/cashier/${c.d.id}/report`, a.token)).d.system.expectedPix === 21);
ok('fecha caixa', (await call('POST', '/cashier/close', a.token, { cashierId: c.d.id, finalVal: 121 })).s === 200);
ok('jornada', (await call('POST', '/shifts', a.token, { name: 'Noite', startTime: '18:00', endTime: '02:00' })).s === 200);
ok('jornada inválida', (await call('POST', '/shifts', a.token, { name: 'N', startTime: '99:00', endTime: '02:00' })).s === 400);
ok('forma de pagamento', (await call('POST', '/payments', a.token, { name: 'Pix', type: 'PIX' })).d.restaurantId === a.user.restaurantId);

ok('CORS bloqueia origem', (await call('GET', '/health', null, null, { Origin: 'https://malicioso.example' })).h.get('access-control-allow-origin') === null);
ok('CORS libera app', (await call('GET', '/health', null, null, { Origin: 'app://.' })).h.get('access-control-allow-origin') === 'app://.');
let last; for (let i = 0; i < 12; i++) last = await login('rest-b', 'dono', 'errada');
ok('limite de tentativas', last.s === 429, last.s);
console.log(`RESULTADO: ${pass} ok, ${fail} falhas`);
process.exit(fail ? 1 : 0);
