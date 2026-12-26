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
const reg = (slug) => call('POST', '/restaurants', null, { restaurantName: slug, restaurantSlug: slug, ownerName: 'Dono', username: 'dono', email: `dono@${slug}.test`, password: 'senha-forte-1' });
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

const w = await call('POST', '/users', a.token, { name: 'Gar', username: 'gar', email: 'gar@rest-a.test', password: 'senha-garcom', role: 'WAITER' }); ok('cria garçom', w.s === 200);
await call('POST', '/users', a.token, { name: 'Coz', username: 'coz', email: 'coz@rest-a.test', password: 'senha-cozinha', role: 'KITCHEN' });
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

  // Computador desconectado quando a comanda saiu: ao reconectar ele busca as pendentes.
  const pend = await call('GET', '/print-requests/pending', a.token);
  const lost = Array.isArray(pend.d) ? pend.d.find((p) => p.id === prints[0]?.id) : null;
  ok('pendentes: comanda que não saiu', pend.s === 200 && lost?.tableNum === 8 && lost.items.length === 2 && lost.items[0].observation === 'sem sal' && lost.status === 'pending', JSON.stringify(pend.d));
  ok('pendentes: conta também volta', pend.d.some((p) => p.status === 'pending_bill' && p.items.length > 0));
  ok('pendentes: garçom não lista', (await call('GET', '/print-requests/pending', wt)).s === 403);
  ok('pendentes: B não vê as de A', !(await call('GET', '/print-requests/pending', b.token)).d.some((p) => p.id === lost?.id));
  await call('PATCH', `/print-requests/${lost?.id}`, a.token, { status: 'printed' });
  ok('pendentes: impressa sai da lista', !(await call('GET', '/print-requests/pending', a.token)).d.some((p) => p.id === lost?.id));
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
  await call('POST', '/users', a.token, { name: 'Gar2', username: 'gar2', email: 'gar2@rest-a.test', password: 'senha-garcom2', role: 'WAITER' });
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

  // Email: obrigatório no cadastro, único no sistema todo, e serve de login sem o @.
  const regEmail = (slug, email) => call('POST', '/restaurants', null, { restaurantName: slug, restaurantSlug: slug, ownerName: 'X', username: 'x', email, password: 'senha-forte-1' });
  ok('registro sem email válido recusado', (await regEmail('rest-c', 'nao-e-email')).s === 400);
  ok('registro com email repetido recusado', (await regEmail('rest-d', 'DONO@rest-a.test')).s === 400);
  const byEmail = await call('POST', '/login', null, { email: ' Dono@Rest-A.test ', password: 'senha-forte-1' });
  ok('login por email', byEmail.s === 200 && byEmail.d.user.restaurantId === a.user.restaurantId && byEmail.d.user.email === 'dono@rest-a.test', JSON.stringify(byEmail.d));
  ok('login por email com senha errada', (await call('POST', '/login', null, { email: 'dono@rest-a.test', password: 'errada-123' })).s === 401);
  ok('login por email inexistente', (await call('POST', '/login', null, { email: 'ninguem@rest-a.test', password: 'senha-forte-1' })).s === 401);
  ok('login antigo continua', (await login('rest-a', 'dono', 'senha-forte-1')).s === 200);
  ok('funcionário sem email recusado', (await call('POST', '/users', a.token, { name: 'S', username: 'sem', password: 'senha-sem-email', role: 'WAITER' })).s === 400);
  ok('funcionário com email de outro recusado', (await call('POST', '/users', a.token, { name: 'S', username: 'sem', email: 'dono@rest-b.test', password: 'senha-sem-email', role: 'WAITER' })).s === 400);
  const team = (await call('GET', `/users/${a.user.restaurantId}`, a.token)).d;
  ok('lista mostra email ao admin', team.some(u => u.email === 'gar@rest-a.test'));
  ok('garçom não vê emails', !JSON.stringify((await call('GET', `/users/${a.user.restaurantId}`, wt)).d).includes('@'));

  const garId = w.d.user.id;
  ok('admin troca email do garçom', (await call('PUT', `/users/${garId}`, a.token, { email: 'novo.gar@rest-a.test' })).s === 200);
  ok('email novo entra', (await call('POST', '/login', null, { email: 'novo.gar@rest-a.test', password: 'senha-garcom' })).s === 200);
  ok('email antigo não entra', (await call('POST', '/login', null, { email: 'gar@rest-a.test', password: 'senha-garcom' })).s === 401);
  ok('email repetido na edição recusado', (await call('PUT', `/users/${garId}`, a.token, { email: 'coz@rest-a.test' })).s === 400);
  ok('mesmo email na edição aceito', (await call('PUT', `/users/${garId}`, a.token, { email: 'novo.gar@rest-a.test' })).s === 200);
  ok('garçom não troca email', (await call('PUT', `/users/${garId}`, wt, { email: 'h@h.test' })).s === 403);
  ok('B não troca email de A', (await call('PUT', `/users/${garId}`, b.token, { email: 'h@h.test' })).s === 404);
  await call('POST', '/users', a.token, { name: 'Ger', username: 'ger', email: 'ger@rest-a.test', password: 'senha-gerente', role: 'MANAGER' });
  const gt = (await login('rest-a', 'ger', 'senha-gerente')).d.token;
  ok('gerente troca email do garçom', (await call('PUT', `/users/${garId}`, gt, { email: 'gar@rest-a.test' })).s === 200);
  ok('gerente não troca email do admin', (await call('PUT', `/users/${a.user.id}`, gt, { email: 'h@h.test' })).s === 403);

  // Esqueci minha senha. O servidor de teste grava os emails em MAIL_OUTBOX_FILE.
  const outbox = process.env.MAIL_OUTBOX_FILE;
  if (outbox) {
    const { readFileSync, existsSync } = await import('node:fs');
    const mails = () => existsSync(outbox) ? readFileSync(outbox, 'utf8').trim().split('\n').filter(Boolean).map(JSON.parse) : [];
    const lastCode = (to) => { const m = mails().filter(x => x.to === to).pop(); return m && m.text.match(/: (\d{6})/)[1]; };
    await new Promise(r => setTimeout(r, 300));
    const before = mails().length;
    const unknown = await call('POST', '/password/forgot', null, { email: 'ninguem@nada.test' });
    ok('esqueci: conta inexistente responde igual', unknown.s === 200 && unknown.d.message.includes('Se a conta'));
    const sent = await call('POST', '/password/forgot', null, { email: 'GAR@rest-a.test' });
    await new Promise(r => setTimeout(r, 500));
    ok('esqueci: resposta igual para conta real', sent.s === 200 && sent.d.message === unknown.d.message);
    ok('esqueci: só um email enviado', mails().length === before + 1, mails().length - before);
    const code = lastCode('gar@rest-a.test');
    ok('esqueci: email tem código de 6 dígitos', /^\d{6}$/.test(code || ''));
    const wrong = code === '000000' ? '111111' : '000000';
    ok('redefinir: código errado', (await call('POST', '/password/reset', null, { email: 'gar@rest-a.test', code: wrong, newPassword: 'senha-nova-gar' })).s === 400);
    ok('redefinir: senha curta', (await call('POST', '/password/reset', null, { email: 'gar@rest-a.test', code, newPassword: '123' })).s === 400);
    ok('redefinir: código de outra conta', (await call('POST', '/password/reset', null, { email: 'coz@rest-a.test', code, newPassword: 'senha-nova-gar' })).s === 400);
    ok('redefinir: código certo', (await call('POST', '/password/reset', null, { email: 'gar@rest-a.test', code, newPassword: 'senha-nova-gar' })).s === 200);
    ok('redefinir: senha nova entra', (await login('rest-a', 'gar', 'senha-nova-gar')).s === 200);
    ok('redefinir: senha antiga não entra', (await login('rest-a', 'gar', 'senha-garcom')).s === 401);
    ok('redefinir: código não vale duas vezes', (await call('POST', '/password/reset', null, { email: 'gar@rest-a.test', code, newPassword: 'outra-senha-1' })).s === 400);

    // Pelo @restaurante + usuário, e bloqueio depois de 5 erros.
    await call('POST', '/password/forgot', null, { restaurantSlug: '@rest-a', username: 'coz' });
    await new Promise(r => setTimeout(r, 500));
    const cozCode = lastCode('coz@rest-a.test');
    ok('esqueci: por @ + usuário', /^\d{6}$/.test(cozCode || ''));
    const bad = cozCode === '999999' ? '888888' : '999999';
    for (let i = 0; i < 5; i++) await call('POST', '/password/reset', null, { restaurantSlug: 'rest-a', username: 'coz', code: bad, newPassword: 'senha-nova-coz' });
    ok('redefinir: bloqueia após 5 erros', (await call('POST', '/password/reset', null, { restaurantSlug: 'rest-a', username: 'coz', code: cozCode, newPassword: 'senha-nova-coz' })).s === 400);
    ok('redefinir: senha da cozinha intacta', (await login('rest-a', 'coz', 'senha-cozinha')).s === 200);
    ok('esqueci: email não aparece na resposta', !JSON.stringify(sent.d).includes('@'));
  } else console.log('(sem MAIL_OUTBOX_FILE: testes de redefinição de senha pulados)');
}

{
  // Mesa zerada (todos os itens removidos) fecha sem caixa aberto; mesa com valor, não.
  const z = (await call('POST', '/orders', wt, { tableNum: 41, items: [{ id: prodA.id, quantity: 2 }] })).d;
  const zi = (await call('GET', `/orders/${z.id}`, wt)).d.items[0];
  ok('zerada: sem caixa e com valor recusa', (await call('POST', '/orders/close', wt, { tableNum: 41 })).s === 400);
  await call('DELETE', `/orders/items/${zi.id}`, wt); await call('DELETE', `/orders/items/${zi.id}`, wt);
  ok('zerada: total ficou 0', (await call('GET', `/orders/${z.id}`, wt)).d.total === 0);
  ok('zerada: não aceita dinheiro sem caixa', (await call('POST', '/orders/close', wt, { tableNum: 41, paidCash: 5 })).s === 400);
  ok('zerada: não aceita gorjeta sem caixa', (await call('POST', '/orders/close', wt, { tableNum: 41, tip: 1 })).s === 400);
  const zc = await call('POST', '/orders/close', wt, { tableNum: 41, paidCash: 0, paidPix: 0, paidCard: 0, tip: 0 });
  ok('zerada: fecha sem caixa', zc.s === 200 && zc.d.status === 'CONCLUIDO' && zc.d.cashierId === null, JSON.stringify(zc.d));
  ok('zerada: mesa liberada', !(await call('GET', '/orders/open', wt)).d.some((o) => o.tableNum === 41));
  const z2 = (await call('POST', '/orders', wt, { tableNum: 42, items: [{ id: prodA.id, quantity: 1 }] })).d;
  const z2i = (await call('GET', `/orders/${z2.id}`, wt)).d.items[0];
  await call('DELETE', `/orders/items/${z2i.id}`, wt);
  const zp = await call('POST', '/orders/pay', wt, { tableNum: 42 });
  ok('zerada: pagamento zero quita sem caixa', zp.s === 200 && zp.d.isFullyPaid === true, JSON.stringify(zp.d));
  ok('com valor: pagamento sem caixa recusa', (await call('POST', '/orders/pay', wt, { tableNum: 5, paidPix: 21 })).s === 400);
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

{
  const imp = (items, extra = {}, token = a.token) => call('POST', '/products/import', token, { items, ...extra });
  const r1 = await imp([{ name: 'Pastel', price: 12, category: 'Salgados' }, { name: 'Coxinha', price: '7,50', category: 'salgados' }, { name: 'Suco', price: 99, category: catA.name.toUpperCase() }]);
  ok('importar: cria produtos e categoria', r1.s === 200 && r1.d.created === 2 && r1.d.categoriesCreated === 1 && r1.d.skipped === 1, JSON.stringify(r1.d));
  const cats = (await call('GET', '/categories', a.token)).d;
  ok('importar: categoria única e com impressão', cats.filter((c) => c.name.toLowerCase() === 'salgados').length === 1 && cats.find((c) => c.name === 'Salgados')?.kitchen === 'Cozinha Principal');
  const r2 = await imp([{ name: 'pastel', price: 14, category: 'Salgados' }], { updateExisting: true });
  ok('importar: atualiza preço', r2.s === 200 && r2.d.updated === 1 && r2.d.created === 0, JSON.stringify(r2.d));
  const prods = (await call('GET', '/products', a.token)).d;
  ok('importar: preço novo salvo', prods.find((p) => p.name === 'Pastel')?.price === 14 && prods.find((p) => p.name === 'Suco')?.price === 10.5);
  ok('importar: garçom não importa', (await imp([{ name: 'Z', price: 1, category: 'X' }], {}, wt)).s === 403);
  const bad = await imp([{ name: 'Ok', price: 1, category: 'X' }, { name: '', price: 1, category: 'X' }]);
  ok('importar: linha inválida aponta a linha', bad.s === 400 && /Linha 2/.test(bad.d.error), JSON.stringify(bad.d));
  ok('importar: nada gravado se houver erro', !(await call('GET', '/products', a.token)).d.some((p) => p.name === 'Ok'));
  ok('importar: lista vazia', (await imp([])).s === 400);
  ok('importar: limite de 500', (await imp(Array.from({ length: 501 }, (_, i) => ({ name: 'P' + i, price: 1, category: 'X' })))).s === 400);
  ok('importar: B não vê o que A importou', !(await call('GET', '/products', b.token)).d.some((p) => p.name === 'Pastel'));
}
ok('CORS bloqueia origem', (await call('GET', '/health', null, null, { Origin: 'https://malicioso.example' })).h.get('access-control-allow-origin') === null);
ok('CORS libera app', (await call('GET', '/health', null, null, { Origin: 'app://.' })).h.get('access-control-allow-origin') === 'app://.');
let last; for (let i = 0; i < 12; i++) last = await login('rest-b', 'dono', 'errada');
ok('limite de tentativas', last.s === 429, last.s);
console.log(`RESULTADO: ${pass} ok, ${fail} falhas`);
process.exit(fail ? 1 : 0);
