// ABOUTME: The half lineup editor covers home days, so a call-up is filed on the remaining-away cards.
// ABOUTME: Usage: node tests/e2e/roster_setting_lineups.js BASE_URL OWNER_USER OWNER_PASSWORD TEAM SEASON
const { chromium } = require('playwright-core');

const base = process.argv[2];
const username = process.argv[3];
const password = process.argv[4];
const team = (process.argv[5] || 'atl').toLowerCase();
const season = process.argv[6] || '2027';

if (!base || !username || !password) {
  throw new Error('Usage: node tests/e2e/roster_setting_lineups.js BASE_URL OWNER_USER OWNER_PASSWORD TEAM SEASON');
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage();
  await page.goto(`${base}/accounts/login/`);
  await page.click('#password-tab');
  await page.fill('#username-password', username);
  await page.fill('#password', password);
  await page.click('#password-form button[type="submit"], #password-form input[type="submit"]');
  await page.goto(`${base}/teams/${team}/plan/1/${season}/edit/`);
  const note = await page.locator('body').innerText();
  if (!note.includes('These cards cover home games')) {
    throw new Error('The half lineup editor does not say the cards cover home games');
  }
  if (!note.includes('A call-up bats on the')) {
    throw new Error('The half lineup editor does not send a call-up to the remaining-away lineups');
  }
  const awayLink = page.getByRole('link', { name: 'remaining away lineups' });
  if (!(await awayLink.count())) {
    throw new Error('The half lineup editor has no remaining-away lineups link');
  }
  await awayLink.click();
  const awayPath = `/teams/${team}/plan/1/${season}/away/`;
  await page.waitForURL((url) => url.pathname === awayPath);
  const heading = await page.locator('h2').first().textContent();
  if (!heading.includes('Remaining away lineups')) {
    throw new Error(`Unexpected heading: ${heading}`);
  }
  await browser.close();
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
