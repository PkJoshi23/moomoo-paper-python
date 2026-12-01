const state = { snapshot: null, live: null, breadth: null, journal: null, rotation: null, rotationDate: null, rotationFilter: 'all', rotationMotion: !window.matchMedia('(prefers-reduced-motion: reduce)').matches, journalFilter: 'all', view: 'overview' };
let breadthChart = null;
let breadthSeries = new Map();
let breadthChartLabels = {};
let breadthSpinePoints = new Map();
let breadthRanked = [];

const $ = (selector) => document.querySelector(selector);
const money = (value) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: 2 }).format(value);
const shortMoney = (value) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', notation: 'compact', maximumFractionDigits: 2 }).format(value);
const escapeHtml = (value) => String(value ?? '').replace(/[&<>'"]/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[char]));
const timeAgo = (value) => {
  const seconds = Math.max(0, Math.round((Date.now() - new Date(value).getTime()) / 1000));
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return new Date(value).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
};
const clock = (value) => new Date(value).toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', timeZone: 'UTC', hour12: false }) + ' UTC';
const dateTime = (value) => new Date(value).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'UTC', hour12: false }) + ' UTC';
const signedMoney = (value) => `${value >= 0 ? '+' : ''}${money(value)}`;
const quantity = (value) => Number.isInteger(value) ? String(value) : value.toFixed(4);
const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;

const etClock = (at = new Date()) => {
  const parts = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(at);
  const value = (type) => Number(parts.find((part) => part.type === type)?.value);
  return { date: `${value('year')}-${String(value('month')).padStart(2, '0')}-${String(value('day')).padStart(2, '0')}`, minutes: value('hour') * 60 + value('minute') };
};
const etTime = (minutes) => `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, '0')}`;
function marketClock(market) {
  const days = market?.calendar?.days;
  if (!days || !Object.keys(days).length) {
    return { isOpen: Boolean(market?.is_open), detail: `${market?.session || 'US regular session'} · ${String(market?.state || 'unknown').toLowerCase().replaceAll('_', ' ')}` };
  }
  const now = etClock();
  const tradeSeconds = Number(days[now.date]?.trade_seconds || 0);
  if (tradeSeconds <= 0) return { isOpen: false, detail: 'US regular session · market closed' };
  const open = 9 * 60 + 30;
  const close = open + Math.round(tradeSeconds / 60);
  if (now.minutes < open) return { isOpen: false, detail: `US regular session · opens ${etTime(open)} ET` };
  if (now.minutes < close) return { isOpen: true, detail: `US regular session · open until ${etTime(close)} ET` };
  return { isOpen: false, detail: `US regular session · closed at ${etTime(close)} ET` };
}

function toast(message) {
  const element = $('#toast');
  element.textContent = message;
  element.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => element.classList.remove('show'), 3500);
}

function setView(view) {
  state.view = view;
  document.querySelectorAll('.view').forEach((element) => element.classList.toggle('active', element.id === `view-${view}`));
  document.querySelectorAll('.nav-item').forEach((element) => element.classList.toggle('active', element.dataset.view === view));
  $('#page-title').textContent = { overview: 'Overview', breadth: 'Liquid movers', rotation: 'Sector rotation', agents: 'Agents', journal: 'Execution journal', activity: 'Activity', risk: 'Risk & rules' }[view] || 'Overview';
  history.replaceState(null, '', `#${view}`);
  window.scrollTo({ top: 0, behavior: 'smooth' });
  if (view === 'breadth' && state.breadth) renderBreadth();
  if (view === 'rotation' && state.rotation) renderRotation();
  if (view === 'journal' && state.journal) renderJournal();
}

function renderAccount(data) {
  const { account, performance } = data;
  $('#total-assets').textContent = shortMoney(account.total_assets);
  $('#buying-power').textContent = shortMoney(account.buying_power);
  $('#open-positions').innerHTML = `${performance.open_positions}<span class="value-suffix"> / ${data.risk_limits.max_positions}</span>`;
  $('#position-capacity').textContent = performance.open_positions >= data.risk_limits.max_positions ? 'At position cap' : 'Capacity available';
  $('#orders-today').textContent = performance.orders_today;
  $('#equity-value').textContent = money(account.total_assets);
  $('#equity-change').textContent = `${performance.day_pnl >= 0 ? '+' : ''}${money(performance.day_pnl)} today`;
  const market = marketClock(data.market);
  $('#market-state').textContent = market.isOpen ? 'Market open' : 'Market closed';
  $('#market-state').classList.toggle('open', market.isOpen);
  $('#market-detail').textContent = market.detail;
  $('#last-updated').textContent = `Account synced ${timeAgo(account.as_of || data.as_of)}`;
}

function renderPositions(data) {
  const positions = Array.isArray(data.positions) ? data.positions : [];
  $('#positions-count').textContent = `${positions.length} position${positions.length === 1 ? '' : 's'}`;
  if (!positions.length) {
    $('#positions-list').className = 'empty-state';
    $('#positions-list').innerHTML = '<span class="empty-icon"><svg><use href="#i-layers"/></svg></span><strong>No open positions</strong><p>Approved paper orders will appear here after a fill.</p>';
    return;
  }
  $('#positions-list').className = '';
  $('#positions-list').innerHTML = `<div class="table-wrap"><table><thead><tr><th>Symbol</th><th>Qty</th><th>Avg cost</th><th>Last</th><th>Value</th><th>Unrealized</th></tr></thead><tbody>${positions.map((position) => `<tr><td><span class="symbol-cell"><span class="symbol-badge">${escapeHtml(String(position.symbol).slice(0, 2))}</span>${escapeHtml(position.symbol)}</span></td><td>${escapeHtml(quantity(position.quantity))}</td><td>${position.average_cost === null ? '—' : money(position.average_cost)}</td><td>${position.last_price === null ? '—' : money(position.last_price)}</td><td>${position.market_value === null ? '—' : money(position.market_value)}</td><td>${journalPnl(position.unrealized_pnl)}</td></tr>`).join('')}</tbody></table></div>`;
}

function renderCandidates(data) {
  $('#candidates-body').innerHTML = data.candidates.map((candidate) => `
    <tr>
      <td><span class="symbol-cell"><span class="symbol-badge">${escapeHtml(candidate.symbol.slice(0, 2))}</span>${escapeHtml(candidate.symbol)}</span></td>
      <td><span class="decision ${candidate.decision === 'Approved' ? 'approved' : ''}">${escapeHtml(candidate.decision)}</span></td>
      <td><span class="order-type">${escapeHtml(candidate.side)} ${escapeHtml(candidate.order_type)}</span></td>
      <td>${money(candidate.notional)}</td>
      <td>${escapeHtml(candidate.reason)}</td>
    </tr>`).join('');
  $('#universe-count').textContent = `${data.latest_run.selected_universe.length} selected from 5,986`;
  $('#run-result').textContent = data.latest_run.result;
}

function activityItem(event) {
  const kind = event.type === 'review' ? 'success' : event.type === 'blocked' ? 'warning' : '';
  const iconName = event.type === 'review' ? 'check' : event.type === 'blocked' ? 'alert' : event.type === 'universe' ? 'layers' : 'wallet';
  return `<div class="activity-item"><span class="activity-icon ${kind}">${icon(iconName)}</span><div><strong>${escapeHtml(event.title)}</strong><p>${escapeHtml(event.detail)}</p></div><time datetime="${escapeHtml(event.time)}">${timeAgo(event.time)}</time></div>`;
}

function renderActivity(data) {
  $('#recent-activity').innerHTML = data.activity.slice(0, 3).map(activityItem).join('');
  renderFullActivity();
}

function renderFullActivity() {
  if (!state.snapshot) return;
  const query = $('#activity-search').value.trim().toLowerCase();
  const events = state.snapshot.activity.filter((event) => `${event.title} ${event.detail}`.toLowerCase().includes(query));
  $('#full-activity').innerHTML = events.length ? events.map(activityItem).join('') : '<div class="empty-state"><strong>No matching events</strong><p>Try a different filter.</p></div>';
}

function journalRun(runId) {
  if (!runId) return null;
  const recorded = state.journal?.runs?.find((run) => (run.session_id || run.id) === runId);
  const live = state.live?.sessions?.find((run) => run.id === runId);
  return recorded || live || null;
}

function journalRunCell(entry) {
  const run = journalRun(entry.run_id);
  if (!run) return '<span class="journal-unlinked">Not recorded</span>';
  const id = run.session_id || run.id;
  const label = run.result || run.status || 'RUN';
  return `<button class="journal-run" data-journal-run="${escapeHtml(id)}" title="${escapeHtml(run.title || id)}"><span>${escapeHtml(label)}</span><small>${escapeHtml(id.slice(-8))}</small></button>`;
}

function journalPnl(value) {
  if (value === null || value === undefined) return '<span class="muted">—</span>';
  return `<span class="${value >= 0 ? 'positive' : 'negative'}">${signedMoney(value)}</span>`;
}

function journalStatus(status) {
  const value = String(status || 'UNKNOWN');
  const tone = value === 'REJECTED' ? 'warning' : ['FILLED', 'SUBMITTED', 'APPROVED'].includes(value) ? 'success' : 'neutral';
  return `<span class="pill ${tone}">${escapeHtml(value)}</span>`;
}

function renderJournal() {
  const data = state.journal;
  if (!data) return;
  const query = $('#journal-search').value.trim().toLowerCase();
  const entries = data.entries.filter((entry) => {
    const matchesFilter = state.journalFilter === 'all' || entry.event === state.journalFilter;
    const run = journalRun(entry.run_id);
    const haystack = `${entry.symbol} ${entry.status} ${entry.event} ${entry.details} ${entry.source} ${entry.run_id || ''} ${run?.title || ''}`.toLowerCase();
    return matchesFilter && haystack.includes(query);
  });
  const eventLabels = { decision: 'Decision', order: 'Order', fill: 'Fill' };
  $('#journal-as-of').textContent = `Snapshot · ${dateTime(data.as_of)}`;
  $('#journal-account').textContent = `Paper account ${data.account.id} · ${data.account.currency}`;
  $('#journal-rejected').textContent = data.summary.rejected_intents === null ? '—' : data.summary.rejected_intents;
  $('#journal-fills').textContent = data.summary.fills;
  $('#journal-orders').textContent = `${data.summary.orders} order records`;
  $('#journal-realized').textContent = data.summary.realized_pnl === null ? '—' : signedMoney(data.summary.realized_pnl);
  $('#journal-unrealized').textContent = data.summary.unrealized_pnl === null ? '—' : signedMoney(data.summary.unrealized_pnl);
  $('#journal-day-pnl').textContent = `${data.summary.day_pnl === null ? '—' : signedMoney(data.summary.day_pnl)} day P&L`;
  $('#journal-body').innerHTML = entries.length ? entries.map((entry) => `
    <tr>
      <td>${entry.occurred_at ? dateTime(entry.occurred_at) : '—'}</td>
      <td><span class="symbol-cell"><span class="symbol-badge">${escapeHtml(entry.symbol.slice(0, 2))}</span>${escapeHtml(entry.symbol)}</span></td>
      <td>${escapeHtml(eventLabels[entry.event] || entry.event)}</td>
      <td>${journalStatus(entry.status)}</td>
      <td>${entry.quantity === null || entry.quantity === undefined ? '—' : escapeHtml(quantity(entry.quantity))}</td>
      <td>${entry.price === null || entry.price === undefined ? '—' : money(entry.price)}</td>
      <td>${journalPnl(entry.pnl)}</td>
      <td>${journalRunCell(entry)}</td>
      <td class="journal-detail"><span>${escapeHtml(entry.details)}</span><small>${escapeHtml(entry.source)}</small></td>
    </tr>`).join('') : '<tr><td colspan="9"><div class="empty-state"><strong>No matching records</strong><p>Try another event filter or search.</p></div></td></tr>';
  $('#journal-position-count').textContent = `${data.positions.length} position${data.positions.length === 1 ? '' : 's'}`;
  $('#journal-positions-body').innerHTML = data.positions.length ? `<div class="table-wrap"><table><thead><tr><th>Symbol</th><th>Qty</th><th>Average cost</th><th>Last price</th><th>Market value</th><th>Unrealized P&amp;L</th></tr></thead><tbody>${data.positions.map((position) => `<tr><td><span class="symbol-cell">${escapeHtml(position.symbol)}</span></td><td>${escapeHtml(quantity(position.quantity))}</td><td>${position.average_cost === null ? '—' : money(position.average_cost)}</td><td>${position.last_price === null ? '—' : money(position.last_price)}</td><td>${position.market_value === null ? '—' : money(position.market_value)}</td><td>${journalPnl(position.unrealized_pnl)}</td></tr>`).join('')}</tbody></table></div>` : '<div class="empty-state"><span class="empty-icon"><svg><use href="#i-layers"/></svg></span><strong>No open paper positions</strong><p>Fills and unrealized P&amp;L will appear here after execution.</p></div>';
  $('#journal-source-note').textContent = `${data.linkage_note} Rebuilt ${timeAgo(data.as_of)} from Moomoo simulated fills, positions, and account funds. Snapshot data from the last collector run.`;
  document.querySelectorAll('[data-journal-filter]').forEach((button) => button.classList.toggle('active', button.dataset.journalFilter === state.journalFilter));
}

function signedShortMoney(value) {
  return `${value >= 0 ? '+' : '−'}${shortMoney(Math.abs(value))}`;
}

function rotationSession() {
  return state.rotation?.sessions.find((session) => session.date === state.rotationDate) || state.rotation?.sessions[0];
}

function renderRotation() {
  const data = state.rotation;
  const session = rotationSession();
  if (!data || !session) return;
  const stocks = session.sectors.flatMap((sector) => sector.stocks);
  const inflow = stocks.filter((stock) => stock.net_flow > 0).reduce((sum, stock) => sum + stock.net_flow, 0);
  const outflow = stocks.filter((stock) => stock.net_flow < 0).reduce((sum, stock) => sum + stock.net_flow, 0);
  const net = inflow + outflow;
  const query = $('#rotation-search').value.trim().toLowerCase();
  const sectors = session.sectors.map((sector) => {
    const sectorMatch = `${sector.name} ${sector.code}`.toLowerCase().includes(query);
    const contributors = sector.stocks.filter((stock) => {
      const flowMatch = state.rotationFilter === 'all' || (state.rotationFilter === 'inflow' ? stock.net_flow > 0 : stock.net_flow < 0);
      const textMatch = sectorMatch || `${stock.symbol} ${stock.name}`.toLowerCase().includes(query);
      return flowMatch && textMatch;
    });
    return { ...sector, stocks: contributors };
  }).filter((sector) => sector.stocks.length);
  const sessionLabel = new Date(`${session.date}T12:00:00Z`).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });

  $('#rotation-method').textContent = data.method;
  $('#rotation-inflow').textContent = signedShortMoney(inflow);
  $('#rotation-outflow').textContent = signedShortMoney(outflow);
  $('#rotation-net').textContent = signedShortMoney(net);
  $('#rotation-net').className = net >= 0 ? 'positive' : 'negative';
  $('#rotation-bias').textContent = net > 0 ? 'Net money entered tracked contributors' : net < 0 ? 'Net money left tracked contributors' : 'Balanced tracked contributor flow';
  $('#rotation-coverage').textContent = `${session.sectors.length} industries`;
  $('#rotation-date').textContent = `${stocks.length} contributors · ${sessionLabel}`;
  $('#rotation-saved').textContent = `${data.saved_sessions.length} saved session${data.saved_sessions.length === 1 ? '' : 's'}`;
  $('#rotation-source-note').textContent = `${data.coverage_note} ${data.flow_definition}. Rebuilt ${timeAgo(data.as_of)}.`;
  document.querySelectorAll('[data-rotation-filter]').forEach((button) => button.classList.toggle('active', button.dataset.rotationFilter === state.rotationFilter));
  $('#rotation-motion').textContent = state.rotationMotion ? 'Pause dots' : 'Play dots';
  $('#rotation-motion').setAttribute('aria-pressed', String(state.rotationMotion));
  renderRotationChart(sectors, sessionLabel);
}

function renderRotationChart(sectors, sessionLabel) {
  const svg = $('#rotation-chart');
  if (!sectors.length) {
    svg.setAttribute('viewBox', '0 0 1100 260');
    svg.innerHTML = '<text x="550" y="130" text-anchor="middle" font-size="14">No sectors or contributors match this filter.</text>';
    return;
  }
  const flows = sectors.flatMap((sector) => sector.stocks.map((stock) => ({ ...stock, sector: sector.name, sectorY: 0 })));
  const inflowStocks = flows.filter((stock) => stock.net_flow > 0).sort((a, b) => b.net_flow - a.net_flow);
  const outflowStocks = flows.filter((stock) => stock.net_flow < 0).sort((a, b) => a.net_flow - b.net_flow);
  const rowHeight = 21;
  const inflowHeight = Math.max(52, inflowStocks.length * rowHeight + 36);
  const outflowStart = 66 + inflowHeight + 46;
  const height = Math.max(520, outflowStart + outflowStocks.length * rowHeight + 66, sectors.length * 46 + 100);
  const maxFlow = Math.max(1, ...flows.map((stock) => Math.abs(stock.net_flow)));
  const totalIn = inflowStocks.reduce((sum, stock) => sum + stock.net_flow, 0);
  const totalOut = outflowStocks.reduce((sum, stock) => sum + stock.net_flow, 0);
  const sectorTop = 76;
  const sectorSpan = height - 132;
  const sectorPositions = new Map(sectors.map((sector, index) => [sector.name, sectorTop + (sectors.length === 1 ? sectorSpan / 2 : index * sectorSpan / (sectors.length - 1))]));
  let markup = `<defs><linearGradient id="rotation-spine-gradient" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#6ee7b7" stop-opacity=".75"/><stop offset="48%" stop-color="#334155"/><stop offset="52%" stop-color="#334155"/><stop offset="100%" stop-color="#fb7185" stop-opacity=".75"/></linearGradient></defs>`;
  markup += `<text x="24" y="25" class="rotation-spine-label">MOOMOO INDUSTRY PLATES</text><text x="590" y="25" text-anchor="middle" class="rotation-spine-label">FLOW SPINE</text><text x="910" y="25" class="rotation-spine-label">CONTRIBUTOR FLOW</text>`;
  markup += `<line x1="590" y1="48" x2="590" y2="${height - 38}" stroke="url(#rotation-spine-gradient)" stroke-width="2" stroke-linecap="round"/>`;
  markup += `<text x="24" y="50" class="rotation-sector-meta">Net flow · ${escapeHtml(sessionLabel)}</text><text x="590" y="46" text-anchor="middle" class="rotation-spine-value positive">${escapeHtml(signedShortMoney(totalIn))} in</text><text x="590" y="${height - 20}" text-anchor="middle" class="rotation-spine-value negative">${escapeHtml(signedShortMoney(totalOut))} out</text>`;

  sectors.forEach((sector) => {
    const sectorY = sectorPositions.get(sector.name);
    const sectorColor = sector.net_flow >= 0 ? '#6ee7b7' : '#fb7185';
    markup += `<g class="rotation-group" tabindex="0" aria-label="${escapeHtml(`${sector.name}, net ${signedShortMoney(sector.net_flow)}`)}"><title>${escapeHtml(`${sector.name} · ${signedShortMoney(sector.net_flow)} net contributor flow`)}</title>`;
    markup += `<rect x="260" y="${sectorY - 10}" width="26" height="20" rx="7" fill="${sectorColor}" fill-opacity=".16" stroke="${sectorColor}" stroke-opacity=".55"/>`;
    markup += `<text x="24" y="${sectorY - 2}" class="rotation-sector-name">${escapeHtml(sector.name)}</text><text x="24" y="${sectorY + 14}" class="rotation-sector-meta">${sector.stocks.length} shown · ${shortMoney(sector.turnover)} turnover</text><text x="246" y="${sectorY + 4}" text-anchor="end" class="rotation-sector-value" fill="${sectorColor}">${escapeHtml(signedShortMoney(sector.net_flow))}</text></g>`;
  });

  const drawStock = (stock, stockY, index) => {
    const sectorY = sectorPositions.get(stock.sector);
    const positive = stock.net_flow >= 0;
    const color = positive ? '#6ee7b7' : '#fb7185';
    const magnitude = Math.sqrt(Math.abs(stock.net_flow) / maxFlow);
    const width = 0.5 + magnitude * 10;
    const path = `M286 ${sectorY} C430 ${sectorY} 455 ${stockY} 590 ${stockY} C725 ${stockY} 770 ${stockY} 910 ${stockY}`;
    const opacity = 0.12 + magnitude * 0.25;
    markup += `<g class="rotation-group" tabindex="0" aria-label="${escapeHtml(`${stock.sector}, ${stock.symbol}, ${signedShortMoney(stock.net_flow)}`)}"><title>${escapeHtml(`${stock.sector} → ${stock.symbol} · ${signedShortMoney(stock.net_flow)}`)}</title>`;
    markup += `<path class="rotation-ribbon" d="${path}" fill="none" stroke="${color}" stroke-width="${width.toFixed(2)}" stroke-opacity="${opacity.toFixed(3)}" stroke-linecap="round"/><path d="${path}" fill="none" stroke="${color}" stroke-width=".35" stroke-opacity=".38"/>`;
    if (state.rotationMotion) {
      const duration = Math.max(3.2, 8 - magnitude * 4);
      markup += `<circle r="${Math.max(1.8, width / 5).toFixed(2)}" fill="${color}" color="${color}" class="rotation-dot"><animateMotion dur="${duration.toFixed(2)}s" begin="${(-index * 1.7).toFixed(2)}s" repeatCount="indefinite" path="${path}"/></circle>`;
    }
    markup += `<rect x="905" y="${stockY - 5}" width="9" height="10" rx="3" fill="${color}" fill-opacity=".7"/><text x="928" y="${stockY + 4}" class="rotation-stock-symbol">${escapeHtml(stock.symbol)}</text><text x="1080" y="${stockY + 4}" text-anchor="end" class="rotation-stock-value" fill="${color}">${escapeHtml(signedShortMoney(stock.net_flow))}</text></g>`;
  };

  markup += `<text x="910" y="66" class="rotation-spine-label" fill="#6ee7b7">INFLOW</text><text x="1080" y="66" text-anchor="end" class="rotation-spine-value positive">${escapeHtml(signedShortMoney(totalIn))}</text>`;
  inflowStocks.forEach((stock, index) => drawStock(stock, 91 + index * rowHeight, index));
  markup += `<line x1="910" y1="${outflowStart - 30}" x2="1080" y2="${outflowStart - 30}" stroke="#263243" stroke-width="1"/><text x="910" y="${outflowStart - 8}" class="rotation-spine-label" fill="#fb7185">OUTFLOW</text><text x="1080" y="${outflowStart - 8}" text-anchor="end" class="rotation-spine-value negative">${escapeHtml(signedShortMoney(totalOut))}</text>`;
  outflowStocks.forEach((stock, index) => drawStock(stock, outflowStart + 17 + index * rowHeight, index + inflowStocks.length));
  svg.setAttribute('viewBox', `0 0 1100 ${height}`);
  svg.innerHTML = markup;
}

function renderAgents(data) {
  $('#agent-grid').innerHTML = data.agents.map((agent, index) => `
    <article class="agent-card">
      <div class="agent-card-head"><span class="agent-symbol">${icon(index === 0 ? 'bot' : index === 1 ? 'chart' : index === 2 ? 'layers' : 'shield')}</span><span class="pill ${index === 3 ? 'success' : 'neutral'}">${escapeHtml(agent.status)}</span></div>
      <h3>${escapeHtml(agent.name)}</h3><span class="agent-version">${escapeHtml(agent.version)}</span>
      <p>${escapeHtml(agent.role)}</p>
      <div class="agent-card-foot"><span>Model · ${escapeHtml(agent.model)}</span><span>${index === 0 ? 'Moomoo access' : 'Network-free'}</span></div>
    </article>`).join('');
}

const runCredits = (run) => {
  const value = run.credits ?? run.usage?.total_credits;
  return value === null || value === undefined ? '—' : Number(value).toFixed(2);
};

function renderRuns(data) {
  const liveRuns = state.live?.sessions?.length ? state.live.sessions : [];
  const fallback = [{
    id: data.latest_run.session_id,
    title: data.latest_run.title,
    status: data.latest_run.status,
    result: data.latest_run.result,
    created_at: data.latest_run.started_at,
    usage: { total_credits: data.latest_run.credits },
  }];
  const runs = liveRuns.length ? liveRuns : fallback;
  $('#runs-body').innerHTML = runs.slice(0, 10).map((run) => `
    <tr><td><span class="symbol-cell">${escapeHtml(run.title || run.id)}</span></td><td><span class="pill ${run.status === 'running' ? 'success' : 'neutral'}">${escapeHtml(run.status)}</span></td><td>${escapeHtml(run.result || data.latest_run.result)}</td><td>${run.created_at ? timeAgo(run.created_at) : '—'}</td><td>${runCredits(run)}</td></tr>`).join('');
}

function renderRisk(data) {
  const limits = data.risk_limits;
  const cards = [
    ['Max order', money(limits.max_order_usd), 'Notional per simulated order'],
    ['Max positions', limits.max_positions, 'Concurrent open positions'],
    ['Min assets', money(limits.min_assets_usd), 'Fail closed below this balance'],
    ['Max spread', `${limits.max_spread_bps} bps`, 'Bid-ask spread ceiling'],
    ['Max quote age', `${limits.max_quote_age_seconds}s`, 'Freshness gate before submission'],
    ['Orders per run', limits.max_orders_per_run, 'New submissions maximum'],
  ];
  $('#risk-grid').innerHTML = cards.map(([label, value, note]) => `<article class="risk-card"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong><p>${escapeHtml(note)}</p></article>`).join('');
}

function renderPulse(data) {
  const latest = state.live?.latestSession;
  const running = latest?.status === 'running';
  $('#agent-pulse-status').textContent = running ? 'Running' : 'Standby';
  $('#agent-pulse-status').className = `pill ${running ? 'success' : 'neutral'}`;
  $('#pulse-message').textContent = running ? 'Executing a trading cycle' : marketClock(data.market).isOpen ? 'Waiting for next scheduled cycle' : 'Waiting for market open';
  $('#next-run').textContent = clock(data.deployment.next_run);
  $('#reviewer-status').textContent = data.latest_run.reviewer;
}

const percent = (value) => `${value >= 0 ? '+' : ''}${value.toFixed(2)}%`;
const breadthChange = (stock) => stock.paths?.RTH?.at(-1)?.v ?? null;

function sparkline(stock) {
  const points = stock.paths.RTH;
  if (points.length < 2) return '<svg class="mover-spark" viewBox="0 0 74 25"></svg>';
  const values = points.map((point) => point.v);
  const min = Math.min(0, ...values);
  const max = Math.max(0, ...values);
  const range = max - min || 1;
  const path = points.map((point, index) => `${index ? 'L' : 'M'}${(2 + index / (points.length - 1) * 70).toFixed(2)},${(22 - (point.v - min) / range * 19).toFixed(2)}`).join(' ');
  const color = values.at(-1) >= 0 ? '#6ee7b7' : '#fb7185';
  return `<svg class="mover-spark" viewBox="0 0 74 25" aria-hidden="true"><path d="M2 22.5 H72" stroke="#263244" stroke-width=".6"/><path d="${path}" fill="none" stroke="${color}" stroke-width="1.3"/></svg>`;
}

function moverRows(stocks) {
  if (!stocks.length) return '<div class="mover-empty">No eligible stocks in this snapshot.</div>';
  return stocks.map((stock, index) => {
    const change = breadthChange(stock);
    return `<div class="mover-row" data-breadth-symbol="${escapeHtml(stock.symbol)}" title="${escapeHtml(stock.name)} · ${shortMoney(stock.turnover)} turnover"><span class="mover-rank">${String(index + 1).padStart(2, '0')}</span><span><strong class="mover-symbol">${escapeHtml(stock.symbol)}</strong><span class="mover-name">${escapeHtml(stock.name)}</span></span><span class="mover-change ${change >= 0 ? 'positive' : 'negative'}">${percent(change)}</span>${sparkline(stock)}<span class="mover-tag ${stock.spread_bps <= 10 ? 'in' : 'out'}">${stock.spread_bps.toFixed(1)} bp</span></div>`;
  }).join('');
}

function breadthTimeKey(time) {
  if (typeof time === 'string') return time;
  return `${time.year}-${String(time.month).padStart(2, '0')}-${String(time.day).padStart(2, '0')}`;
}

function chartPath(stock) {
  const points = stock.paths.RTH;
  const sampled = points.filter((point) => Number(point.t.slice(3)) % 30 === 0);
  if (points.length && sampled.at(-1) !== points.at(-1)) sampled.push(points.at(-1));
  if (points.length && sampled[0] !== points[0]) sampled.unshift(points[0]);
  return sampled;
}

function renderBreadthChart(stocks, limit) {
  const container = $('#breadth-chart');
  const chartApi = window.LightweightCharts;
  if (!chartApi || !container.clientWidth) return;
  if (breadthChart) breadthChart.remove();
  breadthSeries = new Map();
  breadthChartLabels = {};
  const categories = new Map([...new Set(stocks.flatMap((stock) => chartPath(stock).map((point) => point.t)))].sort().map((time, index) => [time, new Date(Date.UTC(2000, 0, index + 1)).toISOString().slice(0, 10)]));
  const rankedSymbols = new Map(stocks.map((stock) => [stock.symbol, breadthChange(stock) >= 0 ? 'gain' : 'loss']));
  breadthChart = chartApi.createChart(container, {
    autoSize: true,
    layout: { background: { color: 'transparent' }, textColor: '#8290a3', fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 10 },
    grid: { vertLines: { color: 'rgba(35, 45, 58, 0.42)' }, horzLines: { color: 'rgba(35, 45, 58, 0.55)' } },
    crosshair: { mode: chartApi.CrosshairMode.Normal, vertLine: { color: '#64748b', labelBackgroundColor: '#334155' }, horzLine: { color: '#64748b', labelBackgroundColor: '#334155' } },
    rightPriceScale: { borderColor: '#232d3a', scaleMargins: { top: 0.08, bottom: 0.12 }, autoscaleInfoProvider: () => ({ priceRange: { min: -limit, max: limit } }) },
    timeScale: { borderColor: '#232d3a', timeVisible: false, secondsVisible: false, rightOffset: 2, tickMarkFormatter: (time) => breadthChartLabels[breadthTimeKey(time)] || '' },
    localization: { priceFormatter: (value) => `${value > 0 ? '+' : ''}${value.toFixed(0)}%`, timeFormatter: (time) => breadthChartLabels[breadthTimeKey(time)] || '' },
  });
  stocks.forEach((stock) => {
    const path = chartPath(stock);
    if (path.length < 2) return;
    const rank = rankedSymbols.get(stock.symbol);
    const data = path.map((point) => {
      const time = categories.get(point.t);
      breadthChartLabels[time] = point.t;
      return { time, value: point.v };
    });
    const series = breadthChart.addSeries(chartApi.LineSeries, {
      color: rank === 'gain' ? '#34d399' : rank === 'loss' ? '#fb7185' : 'rgba(100, 116, 139, 0.24)',
      lineWidth: rank ? 1.6 : 0.6,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerRadius: rank ? 3 : 2,
      title: stock.symbol,
    });
    series.setData(data);
    breadthSeries.set(stock.symbol, { series, stock, last: data.at(-1) });
  });
  breadthChart.timeScale().fitContent();
  breadthChart.subscribeCrosshairMove((param) => {
    const readout = $('#breadth-chart-readout');
    if (!param.time) {
      readout.textContent = 'Hover a line to inspect a stock.';
      return;
    }
    const match = [...breadthSeries.values()].find((item) => param.seriesData.has(item.series));
    const value = match ? param.seriesData.get(match.series)?.value : undefined;
    readout.textContent = match && value !== undefined ? `${match.stock.symbol} · ${breadthChartLabels[breadthTimeKey(param.time)] || ''} ET · ${percent(value)}` : 'Hover a line to inspect a stock.';
  });
}

function renderBreadthSpine(stocks, limit) {
  const svg = $('#breadth-spine-chart');
  const width = 180;
  const height = 360;
  const top = 30;
  const bottom = 24;
  const center = 88;
  const plotHeight = height - top - bottom;
  const binCount = 28;
  const counts = Array(binCount).fill(0);
  const yFor = (value) => top + (limit - value) / (limit * 2) * plotHeight;
  stocks.forEach((stock) => {
    const value = breadthChange(stock);
    const index = Math.max(0, Math.min(binCount - 1, Math.floor((value + limit) / (limit * 2) * binCount)));
    counts[index] += 1;
  });
  const smooth = counts.map((_, index) => counts.slice(Math.max(0, index - 1), index + 2).reduce((sum, value) => sum + value, 0));
  const maxDensity = Math.max(1, ...smooth);
  breadthSpinePoints = new Map();
  const area = (side) => {
    const points = smooth.map((count, index) => {
      const value = -limit + (index + 0.5) / binCount * limit * 2;
      return [center + side * count / maxDensity * 48, yFor(value)];
    });
    return `M${center},${top} L${points.map(([x, y]) => `${x.toFixed(2)},${y.toFixed(2)}`).join(' L')} L${center},${height - bottom} Z`;
  };
  const labels = [-limit, 0, limit].map((value) => `<text x="174" y="${yFor(value) + 3}" text-anchor="end" fill="#65748a" font-size="8">${value > 0 ? '+' : ''}${value}%</text>`).join('');
  svg.innerHTML = `<path d="${area(1)}" fill="rgba(110,231,183,.17)" stroke="#6ee7b7" stroke-width=".7"/><path d="${area(-1)}" fill="rgba(251,113,133,.15)" stroke="#fb7185" stroke-width=".7"/><line x1="${center}" y1="${top}" x2="${center}" y2="${height - bottom}" stroke="#334155" stroke-width=".7" stroke-dasharray="3 4"/>${labels}`;
  stocks.forEach((stock) => {
    const value = breadthChange(stock);
    const index = Math.max(0, Math.min(binCount - 1, Math.floor((value + limit) / (limit * 2) * binCount)));
    breadthSpinePoints.set(stock.symbol, { x: center + (value >= 0 ? 1 : -1) * smooth[index] / maxDensity * 48, y: yFor(value), value });
  });
}

function renderBreadthConnectors() {
  const overlay = $('#breadth-connectors');
  if (!breadthChart || window.innerWidth <= 760 || state.view !== 'breadth') {
    overlay.innerHTML = '';
    return;
  }
  const linkage = $('#breadth-linkage').getBoundingClientRect();
  const chart = $('#breadth-chart').getBoundingClientRect();
  const spine = $('#breadth-spine-chart').getBoundingClientRect();
  if (!linkage.width || !chart.width || !spine.width) return;
  overlay.setAttribute('viewBox', `0 0 ${linkage.width} ${linkage.height}`);
  const paths = [];
  stocks.forEach((stock) => {
    const tone = breadthChange(stock) >= 0 ? '#6ee7b7' : '#fb7185';
    const item = breadthSeries.get(stock.symbol);
    const spinePoint = breadthSpinePoints.get(stock.symbol);
    const row = document.querySelector(`[data-breadth-symbol="${stock.symbol}"]`);
    if (!item || !spinePoint || !row) return;
    const x = breadthChart.timeScale().timeToCoordinate(item.last.time);
    const y = item.series.priceToCoordinate(item.last.value);
    const rowRect = row.getBoundingClientRect();
    if (x === null || y === null) return;
    const startX = chart.left - linkage.left + x;
    const startY = chart.top - linkage.top + y;
    const spineX = spine.left - linkage.left + spinePoint.x / 180 * spine.width;
    const spineY = spine.top - linkage.top + spinePoint.y / 360 * spine.height;
    const endX = rowRect.left - linkage.left;
    const endY = rowRect.top - linkage.top + rowRect.height / 2;
    const bend = Math.max(24, (spineX - startX) * 0.45);
    paths.push(`<path class="connector-path" stroke="${tone}" d="M${startX.toFixed(1)},${startY.toFixed(1)} C${(startX + bend).toFixed(1)},${startY.toFixed(1)} ${(spineX - bend).toFixed(1)},${spineY.toFixed(1)} ${spineX.toFixed(1)},${spineY.toFixed(1)} C${(spineX + 55).toFixed(1)},${spineY.toFixed(1)} ${(endX - 35).toFixed(1)},${endY.toFixed(1)} ${endX.toFixed(1)},${endY.toFixed(1)}"/><circle class="connector-dot" cx="${spineX.toFixed(1)}" cy="${spineY.toFixed(1)}" r="2" fill="${tone}"/>`);
  });
  overlay.innerHTML = paths.join('');
}

function renderBreadth() {
  const data = state.breadth;
  if (!data) return;
  const stocks = data.stocks.filter((stock) => breadthChange(stock) !== null);
  breadthRanked = stocks;
  const advancers = stocks.filter((stock) => breadthChange(stock) > 0).length;
  const decliners = stocks.filter((stock) => breadthChange(stock) < 0).length;
  const unchanged = stocks.length - advancers - decliners;
  const turnover = stocks.reduce((sum, stock) => sum + (stock.turnover || 0), 0);
  const maxMove = Math.max(0, ...stocks.flatMap((stock) => stock.paths.RTH.map((point) => Math.abs(point.v))));
  const limit = Math.max(1, Math.ceil(maxMove));
  const sessionDate = new Date(`${data.session_date}T12:00:00Z`).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
  const sessionTimes = [...new Set(stocks.flatMap((stock) => stock.paths.RTH.map((point) => point.t)))].sort();
  const coverage = sessionTimes.length ? `${sessionTimes[0]}–${sessionTimes.at(-1)} ET` : data.sessions.RTH.window;

  $('#breadth-date').textContent = `Latest RTH · ${sessionDate}`;
  $('#breadth-coverage').textContent = `${coverage} · not live`;
  $('#breadth-universe').textContent = `${data.universe.eligible} of ${data.universe.ranked} turnover-ranked US names passed the common-stock, price, suspension, and spread checks.`;
  $('#breadth-advancers').textContent = advancers;
  $('#breadth-decliners').textContent = decliners;
  $('#breadth-unchanged').textContent = unchanged;
  $('#breadth-tracked').textContent = stocks.length.toLocaleString();
  $('#breadth-advance-share').textContent = `${stocks.length ? (advancers / stocks.length * 100).toFixed(1) : '0.0'}% advancing`;
  $('#breadth-decline-share').textContent = `${stocks.length ? (decliners / stocks.length * 100).toFixed(1) : '0.0'}% declining`;
  $('#breadth-turnover').textContent = `${shortMoney(turnover)} turnover`;
  $('#breadth-balance-gain').style.width = `${stocks.length ? advancers / stocks.length * 100 : 0}%`;
  $('#breadth-balance-loss').style.width = `${stocks.length ? decliners / stocks.length * 100 : 0}%`;
  $('#breadth-chart-count').textContent = `${stocks.length.toLocaleString()} names`;
  $('#breadth-max-move').textContent = `${maxMove.toFixed(1)}% max move`;

  renderBreadthChart(stocks, limit);
  renderBreadthSpine(stocks, limit);
  $('#breadth-gainers').innerHTML = moverRows(stocks);
  $('#breadth-source-note').textContent = `${data.universe.source}. Rebuilt ${timeAgo(data.as_of)} from a fresh US turnover ranking; no saved symbol list. Price paths use 15-minute RTH bars. Liquidity fields use the latest Moomoo quote snapshot. Dated data, not a live feed.`;
  requestAnimationFrame(renderBreadthConnectors);
}

function render(data) {
  renderAccount(data);
  renderPositions(data);
  renderCandidates(data);
  renderActivity(data);
  renderAgents(data);
  renderRuns(data);
  renderRisk(data);
  renderPulse(data);
}

async function loadLiveStatus({ silent = false } = {}) {
  const button = $('#refresh-button');
  if (!silent) button.classList.add('loading');
  try {
    const response = await fetch('/functions/v1/app/api/status', { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (response.status === 401) {
      $('#connection-badge').className = 'connection-badge stale';
      $('#connection-badge').innerHTML = '<span class="status-dot"></span>Sign-in required';
      if (!silent) toast('Sign in to view live agent status.');
      return;
    }
    if (!response.ok) throw new Error('Status service unavailable');
    const payload = await response.json();
    if (payload.ok !== true || !payload.live) throw new Error('Invalid status response');
    state.live = payload.live;
    $('#connection-badge').className = 'connection-badge live';
    $('#connection-badge').innerHTML = '<span class="status-dot"></span>Live agent status';
    renderRuns(state.snapshot);
    renderPulse(state.snapshot);
    if (!silent) toast('Live agent status refreshed.');
  } catch {
    $('#connection-badge').className = 'connection-badge stale';
    $('#connection-badge').innerHTML = '<span class="status-dot"></span>Snapshot mode';
    if (!silent) toast('Live status is unavailable. Showing the last verified snapshot.');
  } finally {
    if (!silent) button.classList.remove('loading');
  }
}

async function loadLiveData() {
  try {
    const response = await fetch('/functions/v1/app/api/live', { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } });
    if (!response.ok) throw new Error('Live account data unavailable');
    const payload = await response.json();
    if (payload.ok !== true || !payload.snapshot) throw new Error('Invalid live account response');
    state.snapshot = { ...state.snapshot, ...payload.snapshot };
    state.liveDataAt = payload.fetched_at;
    if (payload.journal) state.journal = payload.journal;
    render(state.snapshot);
    renderJournal();
    return true;
  } catch {
    return false;
  }
}

let refreshing = false;
async function refreshDashboard({ manual = false } = {}) {
  if (refreshing) return;
  refreshing = true;
  const button = $('#refresh-button');
  if (manual) button.classList.add('loading');
  try {
    const [liveData] = await Promise.all([loadLiveData(), loadLiveStatus({ silent: true })]);
    if (manual) toast(liveData ? 'Dashboard refreshed from Moomoo.' : 'Live account data is unavailable. Showing the last verified snapshot.');
  } finally {
    if (manual) button.classList.remove('loading');
    refreshing = false;
  }
}

async function loadBreadth() {
  try {
    const response = await fetch('./data/market-breadth.json', { cache: 'no-store' });
    if (!response.ok) throw new Error('Breadth snapshot unavailable');
    state.breadth = await response.json();
    renderBreadth();
  } catch {
    $('#breadth-date').textContent = 'Snapshot unavailable';
    $('#breadth-source-note').textContent = 'The market-breadth snapshot could not be loaded.';
    toast('Liquid movers is unavailable. The rest of the dashboard still works.');
  }
}

async function loadJournal() {
  try {
    const response = await fetch('./data/execution-journal.json', { cache: 'no-store' });
    if (!response.ok) throw new Error('Journal snapshot unavailable');
    state.journal = await response.json();
    renderJournal();
  } catch {
    $('#journal-as-of').textContent = 'Snapshot unavailable';
    $('#journal-source-note').textContent = 'The execution-journal snapshot could not be loaded.';
    toast('Execution journal is unavailable. The rest of the dashboard still works.');
  }
}

async function loadRotation() {
  try {
    const response = await fetch('./data/sector-rotation.json', { cache: 'no-store' });
    if (!response.ok) throw new Error('Sector rotation unavailable');
    state.rotation = await response.json();
    state.rotationDate = state.rotation.sessions[0]?.date || null;
    $('#rotation-session').innerHTML = state.rotation.sessions.map((session) => {
      const date = new Date(`${session.date}T12:00:00Z`).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC' });
      return `<option value="${escapeHtml(session.date)}">${escapeHtml(session.label)} · ${date}</option>`;
    }).join('');
    renderRotation();
  } catch {
    $('#rotation-method').textContent = 'Sector rotation snapshot unavailable.';
    $('#rotation-source-note').textContent = 'The sector-rotation snapshot could not be loaded.';
    toast('Sector rotation is unavailable. The rest of the dashboard still works.');
  }
}

async function loadDashboard() {
  try {
    const response = await fetch('./data/snapshot.json', { cache: 'no-store' });
    if (!response.ok) throw new Error('Snapshot unavailable');
    state.snapshot = await response.json();
    render(state.snapshot);
    await Promise.all([loadBreadth(), loadJournal(), loadRotation()]);
    if (['localhost', '127.0.0.1'].includes(location.hostname)) {
      $('#connection-badge').className = 'connection-badge stale';
      $('#connection-badge').innerHTML = '<span class="status-dot"></span>Local preview';
    } else {
      await refreshDashboard();
    }
  } catch {
    toast('The dashboard snapshot could not be loaded.');
  }
}

document.querySelectorAll('[data-view]').forEach((button) => button.addEventListener('click', () => setView(button.dataset.view)));
document.querySelectorAll('[data-view-link]').forEach((link) => link.addEventListener('click', (event) => { event.preventDefault(); setView(link.dataset.viewLink); }));
$('#refresh-button').addEventListener('click', () => refreshDashboard({ manual: true }));
$('#activity-search').addEventListener('input', renderFullActivity);
$('#journal-search').addEventListener('input', renderJournal);
$('#rotation-search').addEventListener('input', renderRotation);
$('#rotation-session').addEventListener('change', (event) => { state.rotationDate = event.target.value; renderRotation(); });
$('#rotation-motion').addEventListener('click', () => { state.rotationMotion = !state.rotationMotion; renderRotation(); });
document.querySelectorAll('[data-rotation-filter]').forEach((button) => button.addEventListener('click', () => { state.rotationFilter = button.dataset.rotationFilter; renderRotation(); }));
document.querySelectorAll('[data-journal-filter]').forEach((button) => button.addEventListener('click', () => { state.journalFilter = button.dataset.journalFilter; renderJournal(); }));
document.addEventListener('click', (event) => {
  const button = event.target.closest('[data-journal-run]');
  if (button) setView('agents');
});
new ResizeObserver(() => requestAnimationFrame(renderBreadthConnectors)).observe($('#breadth-chart'));
window.addEventListener('hashchange', () => setView(location.hash.slice(1) || 'overview'));

loadDashboard();
const initialView = location.hash.slice(1);
if (['overview', 'breadth', 'rotation', 'agents', 'journal', 'activity', 'risk'].includes(initialView)) setView(initialView);
setInterval(() => {
  if (document.visibilityState !== 'visible') return;
  if (state.snapshot) renderAccount(state.snapshot);
}, 15000);
setInterval(() => {
  if (document.visibilityState === 'visible' && !['localhost', '127.0.0.1'].includes(location.hostname)) refreshDashboard();
}, 60000);
