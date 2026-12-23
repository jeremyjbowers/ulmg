// ABOUTME: End-to-end check of the site frame on a phone and a TV: no page pans sideways, the header scrolls away, controls are finger-sized, fields don't zoom, a TV scales up.
// ABOUTME: Usage: node tests/e2e/mobile_layout.js <base url> <session key> <compiled tailwind css> <team abbreviation> <game id> <screenshot dir>
const { chromium, devices } = require('playwright');
const fs = require('fs');
const path = require('path');

const [, , base, sessionKey, cssPath, team, gameId, outDir] = process.argv;
if (!outDir) {
  console.error('usage: node tests/e2e/mobile_layout.js <base url> <session key> <tailwind css> <team> <game id> <screenshot dir>');
  process.exit(2);
}
const css = fs.readFileSync(cssPath, 'utf8');
const failures = [];
const abbr = team.toLowerCase();

// The pages a manager uses on a phone. The printable roster sheet is built for paper and left out.
const PAGES = [
  '/', '/trades/', '/standings/', '/schedule/', '/leaders/', '/usage/',
  `/teams/${abbr}/`, `/teams/${abbr}/other/`, `/teams/${abbr}/game/`,
  `/teams/${abbr}/usage/`, `/teams/${abbr}/stats/`, `/teams/${abbr}/results/`,
  `/teams/${abbr}/plan/1/`, `/teams/${abbr}/plan/1/edit/`, `/teams/${abbr}/plan/1/away/`,
  `/teams/${abbr}/plan/1/rotation/`, `/teams/${abbr}/plan/1/bullpen/`, `/teams/${abbr}/plan/1/computer/`,
  `/teams/${abbr}/plan/1/roster/`, `/games/${gameId}/`,
  '/my/offseason/draft/', '/my/wishlist/draft/beta/', '/my/api-keys/', '/players/unprotected/',
];

function check(ok, message) {
  if (!ok) failures.push(message);
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${message}`);
}

async function context(browser, options) {
  const ctx = await browser.newContext({ ...options, deviceScaleFactor: 1 });
  const host = new URL(base).hostname;
  await ctx.addCookies([{ name: 'sessionid', value: sessionKey, domain: host, path: '/' }]);
  // The Tailwind CDN is unreachable from a test box: answer it with the locally compiled stylesheet.
  await ctx.route(/^https?:\/\//, (route) => {
    const url = route.request().url();
    if (new URL(url).hostname === host) return route.continue();
    if (/cdn\.tailwindcss\.com/.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'text/javascript',
        body: `document.head.insertAdjacentHTML('beforeend', ${JSON.stringify(`<style>${css}</style>`)});`,
      });
    }
    return route.fulfill({ status: 200, body: '' });
  });
  return ctx;
}

async function phoneChecks(browser, deviceName) {
  const ctx = await context(browser, devices[deviceName]);
  const page = await ctx.newPage();
  for (const url of PAGES) {
    await page.goto(base + url, { waitUntil: 'load' });
    await page.waitForTimeout(150);
    const m = await page.evaluate(() => {
      const header = document.querySelector('.fixed-header');
      const main = document.querySelector('main');
      const small = [...document.querySelectorAll('main button')].filter((b) => {
        const r = b.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && getComputedStyle(b).visibility !== 'hidden' && (r.height < 35.5 || r.width < 35.5);
      }).map((b) => b.textContent.trim().slice(0, 20));
      const zooming = [...document.querySelectorAll('input:not([type=checkbox]):not([type=radio]):not([type=hidden]), select, textarea')]
        .filter((el) => el.getBoundingClientRect().width > 0 && parseFloat(getComputedStyle(el).fontSize) < 16).length;
      return {
        panW: document.documentElement.scrollWidth,
        vw: window.innerWidth,
        headerFixed: header ? getComputedStyle(header).position === 'fixed' : false,
        headerH: header ? header.offsetHeight : 0,
        gap: header && main ? main.getBoundingClientRect().top - header.getBoundingClientRect().bottom : 0,
        small,
        zooming,
      };
    });
    const label = `${deviceName} ${url}`;
    check(m.panW <= m.vw + 1, `${label}: the page does not pan sideways (${m.panW} of ${m.vw} px)`);
    check(!m.headerFixed, `${label}: the header scrolls away`);
    check(m.gap < 24, `${label}: content starts right under the header (gap ${Math.round(m.gap)} px)`);
    check(m.small.length === 0, `${label}: every button is finger-sized${m.small.length ? ' (' + m.small.slice(0, 4).join(', ') + ')' : ''}`);
    check(m.zooming === 0, `${label}: no field makes Safari zoom in (${m.zooming} under 16 px)`);
  }
  await page.goto(base + '/trades/');
  const headerRow = await page.locator('header').evaluate((h) => h.offsetHeight);
  check(headerRow <= 60, `${deviceName}: the top bar is one row (${headerRow} px)`);
  await page.locator('#mobile-menu-button').tap();
  check(await page.locator('#mobile-menu input[name="name"]').isVisible(), `${deviceName}: player search is in the menu`);
  await page.screenshot({ path: path.join(outDir, `${deviceName.replace(/\W+/g, '-')}-menu.png`) });

  await page.goto(base + '/my/offseason/draft/');
  const tiers = await page.locator('#tier-board > div').evaluateAll((els) => els.map((e) => e.getBoundingClientRect().width));
  const boardWidth = await page.locator('#tier-board').evaluate((e) => e.getBoundingClientRect().width);
  check(tiers.length === 5 && tiers.every((w) => w >= boardWidth - 1), `${deviceName}: draft tiers stack full width`);
  await page.screenshot({ path: path.join(outDir, `${deviceName.replace(/\W+/g, '-')}-draft.png`), fullPage: true });
  await ctx.close();
}

async function landscapeCheck(browser) {
  const ctx = await context(browser, devices['iPhone 14 landscape']);
  const page = await ctx.newPage();
  await page.goto(base + `/teams/${abbr}/plan/1/edit/`);
  const fixed = await page.evaluate(() => getComputedStyle(document.querySelector('.fixed-header')).position === 'fixed');
  check(!fixed, 'iPhone 14 landscape: the header scrolls away');
  await ctx.close();
}

async function tvChecks(browser) {
  const ctx = await context(browser, { viewport: { width: 1920, height: 1080 } });
  const page = await ctx.newPage();
  await page.goto(base + `/games/${gameId}/?tv=1`);
  const tv = await page.evaluate(() => ({ cls: document.documentElement.classList.contains('tv'), zoom: document.documentElement.style.zoom }));
  check(tv.cls && Math.abs(parseFloat(tv.zoom) - 1.5) < 0.01, `tv: ?tv=1 scales a 1920 px screen by 1.5 (${tv.zoom})`);
  await page.goto(base + `/teams/${abbr}/`);
  const kept = await page.evaluate(() => document.documentElement.classList.contains('tv'));
  check(kept, 'tv: the choice is remembered on the next page');
  const m = await page.evaluate(() => {
    const header = document.querySelector('.fixed-header');
    const main = document.querySelector('main');
    return { fixed: getComputedStyle(header).position === 'fixed', overlap: header.getBoundingClientRect().bottom - main.getBoundingClientRect().top };
  });
  check(m.fixed && m.overlap <= 1, `tv: the fixed header clears the content (${Math.round(m.overlap)} px)`);
  await page.screenshot({ path: path.join(outDir, 'tv-team.png') });
  await page.goto(base + `/teams/${abbr}/?tv=0`);
  check(!(await page.evaluate(() => document.documentElement.classList.contains('tv'))), 'tv: ?tv=0 turns it off');

  const desk = await page.evaluate(() => document.documentElement.style.zoom);
  check(!desk, 'tv: a desktop browser is not scaled');
  await ctx.close();
}

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const browser = await chromium.launch();
  try {
    await phoneChecks(browser, 'iPhone 14');
    await phoneChecks(browser, 'Pixel 7');
    await landscapeCheck(browser);
    await tvChecks(browser);
  } finally {
    await browser.close();
  }
  if (failures.length) {
    console.error(`\n${failures.length} failed`);
    process.exit(1);
  }
  console.log('\nall mobile layout checks passed');
})();
