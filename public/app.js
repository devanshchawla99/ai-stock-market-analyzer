'use strict';

const $ = id => document.getElementById(id);

const els = {
  form: $('searchForm'),
  input: $('symbol'),
  button: $('analyzeBtn'),
  status: $('status'),
  suggestions: $('suggestions'),
  didYouMean: $('didYouMean'),
  results: $('results')
};

let chart = null;
let chartCurrency = 'USD';
let suggestTimer = null;

// ---------- Formatting ----------

function formatPrice(value, currency) {
  if (value === null || value === undefined) return '-';
  if (currency === 'GBp') return `${value.toFixed(2)}p`;
  try {
    return new Intl.NumberFormat(currency === 'INR' ? 'en-IN' : 'en-US', {
      style: 'currency',
      currency: currency || 'USD'
    }).format(value);
  } catch {
    return value.toFixed(2);
  }
}

const pct = (v, digits = 1) => (v === null || v === undefined ? '-' : `${(v * 100).toFixed(digits)}%`);
const num = (v, digits = 2) => (v === null || v === undefined ? '-' : Number(v).toFixed(digits));
const signClass = v => (v > 0 ? 'pos' : v < 0 ? 'neg' : '');

const PROVIDER_NAMES = {
  alphavantage: 'Alpha Vantage',
  twelvedata: 'Twelve Data',
  yahoo: 'Yahoo Finance',
  finnhub: 'Finnhub',
  google: 'Google News'
};
const providerName = id => PROVIDER_NAMES[id] || id;

// Sets text only if the element exists, so an older index.html doesn't crash the page.
function setText(id, text) {
  const el = $(id);
  if (el) el.textContent = text;
}

function setStatus(text, isError = false) {
  els.status.textContent = text;
  els.status.classList.toggle('error', isError);
}

function fillTable(tableId, rows) {
  const tbody = $(tableId).querySelector('tbody');
  tbody.replaceChildren(
    ...rows.map(([label, value, cls]) => {
      const tr = document.createElement('tr');
      const th = document.createElement('th');
      const td = document.createElement('td');
      th.textContent = label;
      td.textContent = value;
      if (cls) td.className = cls;
      tr.append(th, td);
      return tr;
    })
  );
}

// ---------- Suggestions while typing ----------

els.input.addEventListener('input', () => {
  clearTimeout(suggestTimer);
  const q = els.input.value.trim();
  if (q.length < 2) return;
  suggestTimer = setTimeout(async () => {
    try {
      const res = await fetch(`/api/search?q=${encodeURIComponent(q)}`);
      const { results = [] } = await res.json();
      els.suggestions.replaceChildren(
        ...results.map(c => {
          const opt = document.createElement('option');
          opt.value = c.symbol;
          opt.label = c.name;
          return opt;
        })
      );
    } catch {
      /* suggestions are optional */
    }
  }, 250);
});

// ---------- Analyze ----------

els.form.addEventListener('submit', event => {
  event.preventDefault();
  runAnalysis(els.input.value.trim());
});

async function runAnalysis(query) {
  if (!query) return;
  els.button.disabled = true;
  els.didYouMean.hidden = true;
  setStatus(`Analyzing "${query}"... (checking prices and recent news)`);

  try {
    const res = await fetch(`/api/analyze?symbol=${encodeURIComponent(query)}`);
    const data = await res.json();

    if (!res.ok) {
      let message = data.error || 'Something went wrong.';
      if (data.attempts && data.attempts.length) {
        message += ' Tried: ' + data.attempts.map(a => `${providerName(a.provider)} (${a.error})`).join(', ');
      }
      setStatus(message, true);
      return;
    }

    render(data, query);
    setStatus(`Analysis updated at ${new Date().toLocaleTimeString()}.`);
  } catch {
    setStatus('Could not reach the server. Check that it is running and try again.', true);
  } finally {
    els.button.disabled = false;
  }
}

function render(d, query) {
  els.results.hidden = false;

  // Match info
  const guessed = d.matchType === 'fuzzy' || d.matchType === 'online';
  const showMatchInfo = guessed || d.alternatives.length > 0;
  els.didYouMean.hidden = !showMatchInfo;
  if (showMatchInfo) {
    const lead = document.createElement('span');
    if (guessed) {
      const via = d.foundVia === 'local' ? '' : ` (found via ${providerName(d.foundVia)} search)`;
      lead.textContent = `Showing ${d.name} for "${query}"${via}. ${d.alternatives.length ? 'Did you mean: ' : ''}`;
    } else {
      lead.textContent = 'Also listed as: ';
    }
    const buttons = d.alternatives.map(alt => {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = `${alt.name} (${alt.symbol})`;
      b.addEventListener('click', () => {
        els.input.value = alt.symbol;
        runAnalysis(alt.symbol);
      });
      return b;
    });
    els.didYouMean.replaceChildren(lead, ...buttons);
  }

  // Overview
  $('companyName').textContent = d.name;
  $('companySymbol').textContent = `${d.symbol} on ${d.market.name}`;
  const badge = $('marketBadge');
  badge.textContent = d.market.isOpen ? 'Market open' : 'Market closed';
  badge.className = `badge ${d.market.isOpen ? 'open' : 'closed'}`;

  $('price').textContent = formatPrice(d.price.value, d.currency);
  if (d.price.isProvisional && d.price.quoteTime) {
    const t = new Date(d.price.quoteTime).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', timeZone: d.market.timeZone });
    $('priceLabel').textContent = `Latest price at ${t} exchange time (may be delayed)`;
  } else {
    $('priceLabel').textContent = `Close on ${d.price.date}`;
  }

  const src = d.data;
  const failedHistory = src.historyAttempts
    .filter(a => !a.ok && !a.error.includes('not set'))
    .map(a => providerName(a.provider));
  let line = `History: ${providerName(src.historySource)}${src.historyCached ? ' (cached)' : ''}`;
  if (failedHistory.length) line += `, after ${failedHistory.join(' and ')} failed`;
  line += src.quoteSource ? `. Live price: ${providerName(src.quoteSource)}.` : '. Live price unavailable, showing last close.';
  $('sourceLine').textContent = line;

  $('provisionalNote').hidden = !d.price.isProvisional;

  // Verdict
  const verdict = $('verdict');
  const dir = d.recommendation.includes('BUY') ? 'buy' : d.recommendation.includes('SELL') ? 'sell' : 'hold';
  verdict.className = `verdict ${dir}`;
  $('recommendation').textContent = d.recommendation;

  const a = d.agreement;
  $('agreementText').textContent = dir === 'hold'
    ? `Mixed: ${a.bullish} bullish, ${a.bearish} bearish`
    : `${a.agreeing} of ${a.active} active signals agree (${a.confidence}%)`;

  const position = ((d.score + d.maxScore) / (2 * d.maxScore)) * 100;
  $('scoreMarker').style.left = `${Math.min(100, Math.max(0, position))}%`;
  $('scoreText').textContent = `Weighted score ${d.score > 0 ? '+' : ''}${d.score}`;
  setText('scoreMin', `Sell -${d.maxScore}`);
  setText('scoreMax', `+${d.maxScore} Buy`);

  // Signals
  $('signalList').replaceChildren(
    ...d.signals.map(s => {
      const li = document.createElement('li');
      const icon = document.createElement('span');
      icon.className = `vote ${s.vote > 0 ? 'up' : s.vote < 0 ? 'down' : 'flat'}`;
      icon.textContent = s.vote > 0 ? '+' : s.vote < 0 ? '−' : '○';
      icon.setAttribute('aria-label', s.vote > 0 ? 'Bullish' : s.vote < 0 ? 'Bearish' : 'Neutral');
      const text = document.createElement('span');
      text.textContent = s.text;
      const weight = document.createElement('span');
      weight.className = 'weight';
      weight.textContent = `weight ${s.weight}`;
      li.append(icon, text, weight);
      return li;
    })
  );

  // Indicators
  const ind = d.indicators;
  fillTable('indicatorTable', [
    ['SMA 20', num(ind.sma20)],
    ['SMA 50', num(ind.sma50)],
    ['EMA 20', num(ind.ema20)],
    ['RSI 14', num(ind.rsi14, 1)],
    ['MACD line', num(ind.macd)],
    ['MACD signal', num(ind.macdSignal)],
    ['MACD histogram', num(ind.macdHistogram), signClass(ind.macdHistogram)]
  ]);

  // Risk
  const r = d.risk;
  if (r) {
    fillTable('riskTable', [
      [`Return over ${r.days} days`, pct(r.periodReturn), signClass(r.periodReturn)],
      ['Annualized volatility', pct(r.annualizedVolatility)],
      ['Max drawdown', pct(r.maxDrawdown), 'neg'],
      ['Sharpe ratio', num(r.sharpeRatio)],
      [`${r.days}-day high`, formatPrice(r.periodHigh, d.currency)],
      [`${r.days}-day low`, formatPrice(r.periodLow, d.currency)]
    ]);
    $('riskNote').textContent = `Sharpe ratio uses a ${pct(r.riskFreeRate)} risk-free rate. Volatility and return are annualized over 252 trading days.`;
  }

  // Backtest
  const b = d.backtest;
  if (b.insufficient) {
    fillTable('backtestTable', [['Test period', `${b.testDays} days`]]);
    $('backtestNote').textContent = `Not enough history to backtest (needs ${b.minTestDays}+ test days). Providers with longer history give better results.`;
  } else {
    fillTable('backtestTable', [
      ['Period', `${b.startDate} to ${b.endDate}`],
      ['Strategy return', pct(b.strategyReturn), signClass(b.strategyReturn)],
      ['Buy and hold return', pct(b.buyAndHoldReturn), signClass(b.buyAndHoldReturn)],
      ['Trades', String(b.trades)],
      ['Time in market', pct(b.timeInMarket, 0)],
      [`Buy signals up after ${b.forwardDays} days`, b.buyHitRate === null ? '-' : `${pct(b.buyHitRate, 0)} of ${b.buySignals}`]
    ]);
    $('backtestNote').textContent = `Holds the stock after BUY signals and exits after SELL signals, over ${b.testDays} trading days. Uses price rules only, not news. Excludes trading costs. Past performance does not predict future results.`;
  }

  // AI
  if (d.ai && d.ai.text) {
    $('aiPanel').hidden = false;
    $('aiText').textContent = d.ai.text;
  } else {
    $('aiPanel').hidden = true;
  }

  // News
  renderNews(d.news);

  drawChart(d.chart, d.currency);
}

// ---------- News ----------

function renderNews(news) {
  const panel = $('newsPanel');
  if (!panel) return; // index.html not updated yet

  if (!news || !news.headlines || !news.headlines.length) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;

  const s = news.summary || {};
  const via = `via ${providerName(news.source)}`;
  setText('newsSummary',
    s.status === 'ok' ? `${s.positive} positive, ${s.negative} negative, ${s.neutral} neutral in the last ${s.days} days (${via}).`
    : s.status === 'too_few' ? `Too few recent headlines to judge sentiment (${via}).`
    : `Sentiment labels are unavailable right now (${via}).`
  );

  $('newsList').replaceChildren(
    ...news.headlines.map(h => {
      const li = document.createElement('li');

      const tag = document.createElement('span');
      const sentiment = h.sentiment || 'unrated';
      tag.className = `news-tag ${sentiment}`;
      tag.textContent = sentiment;

      const body = document.createElement('div');
      const safeUrl = /^https?:\/\//i.test(h.url || '');
      const title = document.createElement(safeUrl ? 'a' : 'span');
      title.textContent = h.title;
      if (safeUrl) {
        title.href = h.url;
        title.target = '_blank';
        title.rel = 'noopener noreferrer';
      }

      const meta = document.createElement('p');
      meta.className = 'news-meta';
      const when = h.published
        ? new Date(h.published).toLocaleDateString([], { day: 'numeric', month: 'short' })
        : '';
      meta.textContent = [h.publisher, when, h.reason].filter(Boolean).join(' · ');

      body.append(title, meta);
      li.append(tag, body);
      return li;
    })
  );
}

// ---------- Chart ----------

function drawChart(c, currency) {
  chartCurrency = currency;
  if (!window.Chart) {
    $('chartError').hidden = false;
    return;
  }
  $('chartError').hidden = true;

  const datasets = [
    { label: 'Price', data: c.close, borderColor: '#1b2233', borderWidth: 2, pointRadius: 0, tension: 0.1 },
    { label: 'SMA 20', data: c.sma20, borderColor: '#3b3f99', borderWidth: 1.5, pointRadius: 0 },
    { label: 'SMA 50', data: c.sma50, borderColor: '#d97706', borderWidth: 1.5, pointRadius: 0 },
    { label: 'EMA 20', data: c.ema20, borderColor: '#0f7b4b', borderWidth: 1.5, pointRadius: 0, borderDash: [5, 4] }
  ];

  if (chart) {
    chart.data.labels = c.dates;
    chart.data.datasets.forEach((ds, i) => { ds.data = datasets[i].data; });
    chart.update();
    return;
  }

  chart = new Chart($('priceChart'), {
    type: 'line',
    data: { labels: c.dates, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { labels: { color: '#5d6679', usePointStyle: true, pointStyle: 'line' } },
        tooltip: {
          callbacks: {
            label: ctx => `${ctx.dataset.label}: ${ctx.parsed.y === null ? '-' : formatPrice(ctx.parsed.y, chartCurrency)}`
          }
        }
      },
      scales: {
        x: { ticks: { color: '#5d6679', maxTicksLimit: 8 }, grid: { display: false } },
        y: { ticks: { color: '#5d6679' }, grid: { color: '#eceff4' } }
      }
    }
  });
}