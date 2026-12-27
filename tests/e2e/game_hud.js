// ABOUTME: End-to-end check of the game HUD in a real browser: plays plate appearances on a seeded game served by runserver.
// ABOUTME: Usage: node tests/e2e/game_hud.js <base url> <game id> <session key> <compiled tailwind css> <screenshot dir>
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const [, , base, gameId, sessionKey, cssPath, outDir] = process.argv;
if (!outDir) {
  console.error('usage: node tests/e2e/game_hud.js <base url> <game id> <session key> <tailwind css> <screenshot dir>');
  process.exit(2);
}
const css = fs.readFileSync(cssPath, 'utf8');
const url = `${base}/games/${gameId}/`;
const failures = [];

function check(ok, message) {
  if (!ok) failures.push(message);
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${message}`);
}

async function context(browser, width, height, colorScheme = 'light') {
  const ctx = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: 1, colorScheme });
  const host = new URL(base).hostname;
  await ctx.addCookies([{ name: 'sessionid', value: sessionKey, domain: host, path: '/' }]);
  // The Tailwind CDN is unreachable here: answer it with the locally compiled stylesheet.
  await ctx.route(/cdn\.tailwindcss\.com/, (route) => route.fulfill({
    status: 200,
    contentType: 'text/javascript',
    // The site header's menus need the CDN's in-browser build, so it is hidden, as in the earlier game page screenshots.
    body: `document.head.insertAdjacentHTML('beforeend', ${JSON.stringify(`<style>${css} header{display:none!important} .content-with-fixed-header{padding-top:8px!important}</style>`)});`,
  }));
  await ctx.route((u) => !u.href.startsWith(base) && !/cdn\.tailwindcss\.com/.test(u.href), (route) => route.fulfill({ status: 204, body: '' }));
  const page = await ctx.newPage();
  page.on('pageerror', (error) => failures.push(`page error: ${error}`));
  page.on('console', (msg) => { if (msg.type() === 'error' && !/Failed to load resource|SW reg failed/.test(msg.text())) failures.push(`console: ${msg.text()}`); });
  return page;
}

async function shot(page, name) {
  const file = path.join(outDir, `${name}.png`);
  await page.screenshot({ path: file });
  console.log(`     saved ${file}`);
}

async function resolveNeed(page) {
  // A forced change opens its tab by itself: take the first legal player and confirm.
  const drawer = page.locator('.hud-drawer.open');
  if (!(await drawer.count())) return false;
  await drawer.locator('tr.row').first().click();
  await Promise.all([page.waitForNavigation(), drawer.locator('[data-confirm]').click()]);
  return true;
}

async function play(page, { settle = 5600 } = {}) {
  const button = page.locator('#hud-play');
  if (await button.isDisabled()) {
    if (await resolveNeed(page)) return play(page, { settle });
    throw new Error(`Play is disabled: ${await page.locator('.hud-playdock .hud-why').textContent()}`);
  }
  await Promise.all([page.waitForNavigation(), button.click()]);
  await page.waitForTimeout(settle);
}

async function openTab(page, tab) {
  await page.evaluate((key) => {
    document.querySelectorAll('.hud-drawer').forEach((d) => d.classList.toggle('open', d.getAttribute('data-tab') === key));
  }, tab);
  await page.waitForTimeout(350);
  const drawer = page.locator(`#sub-${tab}`);
  const row = drawer.locator('tr.row').first();
  if (await row.count()) {
    await row.click();
    const compare = (await drawer.locator('[data-compare-text]').textContent()) || '';
    check(!/Pick a player/.test(compare), `${tab}: picking a row fills the comparison line ("${compare.trim().slice(0, 80)}")`);
  }
  return drawer;
}

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const browser = await chromium.launch();

  // Desktop.
  const page = await context(browser, 1320, 900);
  await page.goto(url);
  await page.evaluate(() => { try { localStorage.setItem('ulmg-hud-fast', '0'); } catch (e) {} });
  await page.reload();
  await page.waitForTimeout(2500);
  check(await page.locator('.hud-board').isVisible(), 'the scoreboard is on the page');
  check((await page.locator('#hud-fielders .fielder').count()) === 9, 'nine fielders are drawn');
  const desktopSlots = await page.locator('#hud-order .slot').evaluateAll((els) => els.map((el) => {
    const box = el.getBoundingClientRect();
    return { n: Number(el.textContent), x: box.x, y: box.y };
  }));
  check(desktopSlots.length === 9, 'the desktop batting order has nine slots');
  check(desktopSlots.every((slot, i) => slot.n === i + 1), 'the desktop batting order lists slots 1 through 9');
  check(desktopSlots.every((slot) => Math.abs(slot.y - desktopSlots[0].y) < 8), 'on a desktop the batting order stays one row');
  check(/[+−]\d\.\d/.test(await page.locator('#hud-fielders').textContent()), 'fielders carry ratings in runs');
  const fieldBox = await page.locator('#hud-field').boundingBox();
  const playBox = await page.locator('#hud-play').boundingBox();
  const offenseBox = await page.locator('.hud-offense').boundingBox();
  const defenseBox = await page.locator('.hud-defense').boundingBox();
  check(playBox.y + playBox.height <= 900, 'in a short desktop window the Play button shows without scrolling');
  check(playBox.x + playBox.width <= fieldBox.x || playBox.x >= fieldBox.x + fieldBox.width, 'in a short desktop window the Play button sits in a side column');
  check(offenseBox.x + offenseBox.width <= fieldBox.x, 'in a short desktop window the offense calls sit in the left column');
  check(defenseBox.x >= fieldBox.x + fieldBox.width, 'in a short desktop window the defense calls sit in the right column');
  check(offenseBox.y < fieldBox.y + fieldBox.height && defenseBox.y < fieldBox.y + fieldBox.height, 'in a short desktop window the calls start beside the field, not under it');
  await page.setViewportSize({ width: 1320, height: 1150 });
  const tallField = await page.locator('#hud-field').boundingBox();
  const tallPlay = await page.locator('#hud-play').boundingBox();
  const tallDefense = await page.locator('.hud-defense').boundingBox();
  check(tallPlay.y >= tallField.y + tallField.height && tallDefense.y >= tallField.y + tallField.height, 'in a tall desktop window the calls sit under the field');
  check(tallPlay.y + tallPlay.height <= 1150, 'in a tall desktop window the Play button still shows without scrolling');
  await page.setViewportSize({ width: 1320, height: 900 });
  await shot(page, 'desktop_start');

  // Plate appearances until a hit leaves runners on, catching one mid-animation.
  let midTaken = false;
  let hitTaken = false;
  for (let i = 0; i < 30 && !hitTaken; i++) {
    const button = page.locator('#hud-play');
    if (await button.isDisabled()) { if (await resolveNeed(page)) continue; break; }
    await Promise.all([page.waitForNavigation(), page.keyboard.press('Space')]);
    if (!midTaken) {
      await page.waitForTimeout(250);
      const dice = page.locator('#hud-dice');
      if (await dice.count()) {
        check(await page.locator('#hud-dice .die.rolling').count() > 0, 'the dice tumble before the play');
        check(await page.locator('#hud-field #hud-dice.over-field').count() === 1, 'the dice and card take over the field while they roll');
        await page.waitForTimeout(1300);
        const face = await page.locator('#hud-dice .die.d10').first().evaluate((d) => [d.querySelector('.face').textContent, d.getAttribute('data-face')]);
        check(face[0] === face[1], `the column die settles on the face the server drew (${face[0]} vs ${face[1]})`);
        check(await page.locator('#hud-dice td.hit').count() === 1, 'one card cell is lit after the roll');
        check(await page.locator('#hud-dice td.hit .part.hit').count() === 1, 'the lit cell marks the part the d20 read');
        await shot(page, 'desktop_dice_over_field');
        await page.waitForTimeout(1300);
        check(await page.locator('#hud-field #hud-dice').count() === 0 && await page.locator('#hud-dice').count() === 1, 'after the roll the card goes back under the calls');
        await dice.scrollIntoViewIfNeeded();
        await shot(page, 'desktop_dice_card');
        await page.evaluate(() => window.scrollTo(0, 0));
      }
      await page.waitForTimeout(500);
      await shot(page, 'desktop_mid_animation');
      check(await page.locator('#hud-banner.show').count() + await page.locator('#hud-ball').evaluate((b) => Number(getComputedStyle(b).opacity) > 0 ? 1 : 0) > 0, 'the play animates: the ball or the banner is showing');
      midTaken = true;
    }
    await page.waitForTimeout(5600);
    const banner = (await page.locator('#hud-banner-big').textContent()) || '';
    const runners = await page.locator('#hud-runners .runner').count();
    if (/SINGLE|DOUBLE|TRIPLE|ERROR|BUNT HIT|WALK/.test(banner) && runners > 0) {
      await page.waitForTimeout(400);
      await shot(page, 'desktop_hit_runners_on');
      check(/Speed \d\.\d/.test(await page.locator('#hud-runners').textContent()), 'runners show their speed');
      hitTaken = true;
    }
  }
  check(hitTaken, 'a hit put runners on base');

  // The steal question: each runner's chance, the break-even for these outs, the run value, and the breakdown.
  if (hitTaken) {
    await page.goto(`${url}?confirm=steal`);
    const steal = (await page.locator('.hud-confirm').textContent()) || '';
    check(/\((1B|2B|3B)\): \d+% success • break even: \d+% with (nobody out|1 out|2 outs)\./.test(steal), 'the steal question gives the chance and the break-even');
    const detail = (await page.locator('.hud-steal-row span[title]').first().getAttribute('title')) || '';
    check(/(Card \d+%|Steals of home \d+%).*picked off \d+%/.test(detail), 'each steal row carries its breakdown on hover');
    check(!(await page.locator('.hud-confirm input[type=checkbox]').count()), 'the steal question has no checkboxes');
    const runners = await page.locator('.hud-steal-row').count();
    const sendAll = (await page.locator('.hud-confirm-actions button').textContent()) || '';
    check(sendAll === ({ 1: 'Send him', 2: 'Send both', 3: 'Send all three' })[runners], 'the dialog button names how many runners it sends');
    await shot(page, 'desktop_steal_question');
    await page.goto(url);
  }

  // The substitution panel, tab by tab.
  for (const tab of ['ph', 'pr', 'pit', 'def']) {
    await openTab(page, tab);
    await shot(page, `desktop_panel_${tab}`);
  }
  await page.keyboard.press('Escape');
  await page.waitForTimeout(300);
  check(!(await page.locator('.hud-drawer.open').count()), 'Esc closes the panel');
  check(/\d+% \([+−±]\d+\)/.test(await page.locator('#sub-ph').textContent()), 'pinch hitters show their chance to reach base');

  async function paceOn(id) {
    return (await page.locator(id).getAttribute('aria-pressed')) === 'true';
  }
  // Skip the dice plays the field animation alone, keeps the card under the calls, and is remembered.
  check(!(await paceOn('#hud-skip-dice')), 'the dice show by default');
  await page.locator('#hud-skip-dice').click();
  const skipButton = page.locator('#hud-play');
  if (await skipButton.isDisabled()) await resolveNeed(page);
  await Promise.all([page.waitForNavigation(), page.locator('#hud-play').click()]);
  await page.waitForTimeout(250);
  check(await page.locator('#hud-dice .die.rolling').count() === 0, 'with Skip the dice, no dice roll');
  check(await page.locator('#hud-field #hud-dice').count() === 0, 'with Skip the dice, the field stays on the field');
  check(await paceOn('#hud-skip-dice'), 'Skip the dice is remembered across the reload');
  await page.waitForTimeout(3000);
  await page.locator('#hud-skip-dice').click();

  // Fast skips the animation, and the choice is remembered.
  await page.locator('#hud-fast').click();
  await play(page, { settle: 300 });
  check(await paceOn('#hud-fast'), 'Fast is remembered across the reload');
  check(!(await page.locator('#hud-banner.show').count()), 'Fast shows no animation');
  await page.locator('#hud-fast').click();

  // Phone.
  const phone = await context(browser, 390, 844);
  await phone.goto(url);
  await phone.evaluate(() => { try { localStorage.setItem('ulmg-hud-fast', '0'); } catch (e) {} });
  await phone.reload();
  await phone.waitForTimeout(2500);
  await shot(phone, 'phone_start');
  const phoneSlots = await phone.locator('#hud-order .slot').evaluateAll((els) => els.map((el) => {
    const box = el.getBoundingClientRect();
    return { n: Number(el.textContent), x: box.x, y: box.y };
  }));
  check(phoneSlots.length === 9, 'the phone batting order has nine slots');
  check(phoneSlots.every((slot, i) => slot.n === i + 1), 'the phone batting order lists slots 1 through 9');
  const bySlot = Object.fromEntries(phoneSlots.map((slot) => [slot.n, slot]));
  const sameCol = (a, b) => Math.abs(bySlot[a].x - bySlot[b].x) < 8;
  const sameRow = (a, b) => Math.abs(bySlot[a].y - bySlot[b].y) < 8;
  check(sameCol(1, 2) && sameCol(2, 3), 'on a phone slots 1-3 share a column');
  check(sameCol(4, 5) && sameCol(5, 6), 'on a phone slots 4-6 share a column');
  check(sameCol(7, 8) && sameCol(8, 9), 'on a phone slots 7-9 share a column');
  check(sameRow(1, 4) && sameRow(4, 7), 'on a phone the first row is 1, 4, 7');
  check(sameRow(2, 5) && sameRow(5, 8), 'on a phone the second row is 2, 5, 8');
  check(sameRow(3, 6) && sameRow(6, 9), 'on a phone the third row is 3, 6, 9');
  check(bySlot[1].x < bySlot[4].x && bySlot[4].x < bySlot[7].x, 'on a phone the columns run left to right');
  check(bySlot[1].y < bySlot[2].y && bySlot[2].y < bySlot[3].y, 'on a phone each column runs top to bottom');
  const field = await phone.locator('#hud-field').boundingBox();
  const batterCard = await phone.locator('.hud-batter').boundingBox();
  check(field.y < batterCard.y, 'on a phone the field comes before the cards');
  const dock = await phone.locator('.hud-playdock').evaluate((d) => getComputedStyle(d).position);
  check(dock === 'fixed', 'on a phone Play is pinned to the bottom');
  check(await phone.locator('header').count() === 0, 'the game hides the site nav');
  check(await phone.locator('.hud-playdock #hud-play').count() === 1, 'Play stays in the floating bar');
  check(await phone.locator('.hud-playdock [data-autoplay-open]').count() === 0, 'Autoplay is not in the floating bar');
  const small = await phone.locator('.hud-btn:visible').evaluateAll((buttons) => buttons.filter((b) => b.getBoundingClientRect().height < 44).length);
  check(small === 0, 'every visible button is at least 44px tall');
  const button = phone.locator('#hud-play');
  if (!(await button.isDisabled())) {
    await Promise.all([phone.waitForNavigation(), button.click()]);
    await phone.waitForTimeout(1900);
    await shot(phone, 'phone_mid_animation');
    await phone.waitForTimeout(2600);
  }
  await shot(phone, 'phone_after_play');
  if (await phone.locator('#hud-dice').count()) {
    const wide = await phone.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    check(!wide, 'on a phone the dice card does not scroll the page sideways');
    await phone.locator('#hud-dice').scrollIntoViewIfNeeded();
    await phone.locator('#hud-dice').screenshot({ path: path.join(outDir, 'phone_dice_card.png') });
    await phone.evaluate(() => window.scrollTo(0, 0));
  }
  for (const tab of ['ph', 'pr', 'pit', 'def']) {
    await openTab(phone, tab);
    await shot(phone, `phone_panel_${tab}`);
  }

  // Without JavaScript: the panel opens on its anchor and its form posts.
  const plain = await (await browser.newContext({ viewport: { width: 1320, height: 900 }, javaScriptEnabled: false }));
  await plain.addCookies([{ name: 'sessionid', value: sessionKey, domain: new URL(base).hostname, path: '/' }]);
  await plain.route((u) => !u.href.startsWith(base), (route) => route.fulfill({ status: 204, body: '' }));
  const bare = await plain.newPage();
  await bare.goto(url);
  const pinch = bare.locator('a[data-open="ph"].hud-btn');
  if (await pinch.count()) {
    await pinch.click();
    await bare.waitForTimeout(600);
    const box = await bare.locator('#sub-ph').boundingBox();
    check(box && box.x < 1320, 'without JavaScript, Pinch hit opens the panel on its anchor');
    const choice = bare.locator('#sub-ph input[name=player]:not([disabled])').first();
    await choice.check();
    await Promise.all([bare.waitForNavigation(), bare.locator('#sub-ph button[type=submit]').click()]);
    check(/pinch hits for/.test(await bare.locator('.game-play-by-play').textContent()), 'without JavaScript, the pinch-hit form posts and the change is logged');
  }

  // Dark theme.
  const dark = await context(browser, 1320, 900, 'dark');
  await dark.goto(url);
  await dark.waitForTimeout(800);
  const background = await dark.evaluate(() => getComputedStyle(document.body).backgroundColor);
  check(background === 'rgb(20, 20, 15)', `the dark theme darkens the page (${background})`);
  await shot(dark, 'desktop_dark');

  await browser.close();
  if (failures.length) {
    console.log(`\n${failures.length} problem(s):\n${failures.join('\n')}`);
    process.exit(1);
  }
  console.log('\nall checks passed');
})().catch((error) => { console.error(error); process.exit(1); });
