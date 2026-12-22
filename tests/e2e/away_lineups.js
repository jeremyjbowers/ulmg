// ABOUTME: The remaining-away lineup editor files vs Lefty and vs Righty for road games and leaves the home cards.
// ABOUTME: Usage: node tests/e2e/away_lineups.js BASE_URL OWNER_USER OWNER_PASSWORD TEAM SEASON
const { chromium } = require('playwright-core');

const base = process.argv[2];
const username = process.argv[3];
const password = process.argv[4];
const team = (process.argv[5] || 'atl').toLowerCase();
const season = process.argv[6] || '2027';

if (!base || !username || !password) {
  throw new Error('Usage: node tests/e2e/away_lineups.js BASE_URL OWNER_USER OWNER_PASSWORD TEAM SEASON');
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage();
  await page.goto(`${base}/accounts/login/`);
  await page.click('#password-tab');
  await page.fill('#username-password', username);
  await page.fill('#password', password);
  await page.click('#password-form button[type="submit"], #password-form input[type="submit"]');
  await page.goto(`${base}/teams/${team}/plan/1/${season}/`);
  const awayLink = page.getByRole('link', { name: 'Set remaining away lineups' });
  if (!(await awayLink.count())) {
    throw new Error('The lineups page has no remaining-away lineups link');
  }
  await awayLink.click();
  await page.waitForURL(new RegExp(`/teams/${team}/plan/1/${season}/away/`));
  const heading = await page.locator('h2').first().textContent();
  if (!heading.includes('Remaining away lineups')) {
    throw new Error(`Unexpected heading: ${heading}`);
  }
  const note = await page.locator('body').innerText();
  if (!note.includes('Home games keep the filed lineups')) {
    throw new Error('The away editor does not say home games keep the filed lineups');
  }
  await browser.close();
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
