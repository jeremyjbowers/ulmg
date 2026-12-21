// ABOUTME: Fill-ins under a capped starter on the lineup editor, in a real browser: drag or tap a hitter in, refuse one who starts, remove one, and follow a reorder.
// ABOUTME: Usage: NODE_PATH=/opt/node-tools/node_modules node tests/e2e/lineup_fill.js
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright-core');

function scriptOf(name) {
  const template = fs.readFileSync(path.join(__dirname, '../../ulmg/templates/includes', name), 'utf8');
  const open = template.indexOf('>', template.indexOf('<script')) + 1;
  const close = template.lastIndexOf('</script>');
  if (open <= 0 || close < 0) throw new Error(`${name} has no script block`);
  return template.slice(open, close);
}

function styleOf(name) {
  const template = fs.readFileSync(path.join(__dirname, '../../ulmg/templates/includes', name), 'utf8');
  const open = template.indexOf('<style>');
  const close = template.indexOf('</style>');
  if (open < 0 || close < 0) throw new Error(`${name} has no style block`);
  return template.slice(open, close + '</style>'.length);
}

function card(id, positions, budget) {
  return `<article class="decision-card" draggable="true" data-player="${id}" data-kind="h" data-positions="${positions}" data-budget="${budget}"><a href="/players/${id}/">Hitter ${id}</a></article>`;
}

// Two spots of the vs RHP card. Each bats 300 PA this half.
function spot(order, id, position, positions, budget) {
  return `<li class="lineup-slot" data-index="${order}">
    <div class="slot-frame relative"><div class="slot-body slot-well">${card(id, positions, budget)}</div>
    <button type="button" data-reorder draggable="true">Reorder</button></div>
    <div data-position-buttons><div data-position-main><button type="button" data-position="${position}">${position}</button></div>
    <input type="hidden" class="position-value" name="vs_rhp_position_${order}" value="${position}"></div>
    <input type="hidden" class="player-id" name="vs_rhp_player_${order}" value="${id}">
    <div class="spot-cover" data-spot-cover>
      <span data-cover-line></span><span data-cover-percent></span>
      <div class="cover-bar"><div data-cover-bar></div></div>
    </div>
    <div class="fill-box" data-fill-box>
      <div data-fill-list></div>
      <button type="button" class="fill-drop" data-fill-drop>Drop a fill-in here</button>
      <p class="fill-note" data-fill-note></p>
    </div>
  </li>`;
}

const html = `<!DOCTYPE html>
<html><head>${styleOf('card_board_script.html')}${styleOf('../includes/lineup_column.html')}</head><body>
<div data-stack>
  ${card(9, 'C,DH', 'unlimited')}
  ${card(17, 'LF,DH', '150')}
  ${card(18, '1B,LF,DH', '200')}
  ${card(19, '1B,DH', 'unlimited')}
  ${card(20, 'SS', '300')}
</div>
<form>
  <div class="lineup-column" data-lineup="vs_rhp" data-target="300">
    <ol>
      ${spot(1, 9, 'C', 'C,DH', 'unlimited')}
      ${spot(2, 17, 'DH', 'LF,DH', '150')}
    </ol>
  </div>
</form>
<script>${scriptOf('card_board_script.html')}</script>
<script>${scriptOf('lineup_fill_script.html')}</script>
</body></html>`;

function check(failures, ok, message) {
  if (!ok) failures.push(message);
}

async function drag(page, source, target) {
  await page.evaluate(([from, to]) => {
    const transfer = new DataTransfer();
    const start = document.querySelector(from);
    const drop = document.querySelector(to);
    start.dispatchEvent(new DragEvent('dragstart', { bubbles: true, cancelable: true, dataTransfer: transfer }));
    drop.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: transfer }));
    drop.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: transfer }));
    start.dispatchEvent(new DragEvent('dragend', { bubbles: true, cancelable: true, dataTransfer: transfer }));
  }, [source, target]);
  await page.waitForTimeout(20);
}

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || '/opt/pw-browsers/chromium',
    args: ['--no-sandbox', '--disable-dev-shm-usage'],
  });
  const page = await browser.newPage();
  const failures = [];
  page.on('pageerror', (error) => failures.push(String(error)));
  await page.setContent(html);

  const catcher = page.locator('li[data-index="1"]');
  const designated = page.locator('li[data-index="2"]');
  const percent = (spotLocator) => spotLocator.locator('[data-cover-percent]').textContent();
  const color = (spotLocator) => spotLocator.locator('[data-cover-percent]').evaluate((el) => el.style.color);

  check(failures, (await percent(catcher)) === '100%', `unlimited catcher reads ${await percent(catcher)}`);
  check(failures, (await color(catcher)) === 'rgb(21, 128, 61)', `covered spot is ${await color(catcher)}, not green`);
  check(failures, await catcher.locator('[data-fill-box]').evaluate((el) => el.hidden), 'an unlimited starter shows a fill-in box');
  check(failures, (await percent(designated)) === '50%', `capped DH reads ${await percent(designated)}`);
  check(failures, (await color(designated)) === 'rgb(194, 65, 12)', `short spot is ${await color(designated)}, not orange`);
  check(failures, (await designated.locator('[data-cover-line]').textContent()) === '150 of 300 PA', 'DH line');
  check(failures, (await designated.locator('[data-fill-drop]').textContent()) === 'Short 150 PA: drop a fill-in here', 'DH drop text');
  check(failures, !(await designated.locator('[data-fill-box]').evaluate((el) => el.hidden)), 'capped DH hides its fill-in box');

  await drag(page, '[data-stack] [data-player="18"]', 'li[data-index="2"] [data-fill-drop]');
  const items = designated.locator('[data-fill-item]');
  check(failures, (await items.count()) === 1, `a drag added ${await items.count()} fill-ins`);
  check(failures, (await designated.locator('.player-id').inputValue()) === '17', 'a drop on the fill box changed the starter');
  check(failures, (await items.nth(0).locator('[data-fill-pa]').textContent()) === '+150 PA', 'the fill-in gives 150');
  check(failures, (await items.nth(0).locator('.fill-id').getAttribute('name')) === 'vs_rhp_fill_2', 'the fill-in posts under spot 2');
  check(failures, (await percent(designated)) === '100%', `filled DH reads ${await percent(designated)}`);
  check(failures, (await color(designated)) === 'rgb(21, 128, 61)', 'filled DH is not green');
  const left = await page.locator('[data-stack] [data-player="18"] [data-pa-left]').textContent();
  check(failures, left === '50 of 200 PA left this half', `the list reads "${left}"`);

  await page.locator('[data-stack] [data-player="9"]').click();
  await designated.locator('[data-fill-drop]').click();
  check(failures, (await items.count()) === 1, 'a hitter who starts on this card was added as a fill-in');
  const refused = await designated.locator('[data-fill-note]').textContent();
  check(failures, refused.includes('starts on this card'), `refusal reads "${refused}"`);

  await page.locator('[data-stack] [data-player="20"]').click();
  await designated.locator('[data-fill-drop]').click();
  check(failures, (await designated.locator('[data-fill-note]').textContent()).includes("can't play DH") === false, 'anyone can fill DH');
  check(failures, (await items.count()) === 2, `a tap added ${await items.count() - 1} fill-ins`);
  check(failures, (await items.nth(1).locator('[data-fill-pa]').textContent()) === '+0 PA', 'a fill-in past a covered spot gives 0');

  await items.nth(1).locator('[data-fill-remove]').click();
  await items.nth(0).locator('[data-fill-remove]').click();
  check(failures, (await items.count()) === 0, 'remove left fill-ins');
  check(failures, (await percent(designated)) === '50%', `after removing, DH reads ${await percent(designated)}`);

  await drag(page, '[data-stack] [data-player="18"]', 'li[data-index="2"] [data-fill-drop]');
  await designated.locator('[data-reorder]').click();
  await catcher.locator('[data-reorder]').click();
  await page.waitForTimeout(20);
  const moved = page.locator('li[data-index="1"] [data-fill-item]');
  check(failures, (await moved.count()) === 1, 'the fill-in stayed behind when the DH moved up');
  check(failures, (await moved.locator('.fill-id').getAttribute('name')) === 'vs_rhp_fill_1', 'the moved fill-in posts under spot 1');
  check(failures, (await page.locator('li[data-index="1"] .position-value').inputValue()) === 'DH', 'spot 1 is not the DH');

  await browser.close();
  if (failures.length) {
    console.error(failures.join('\n'));
    process.exit(1);
  }
  console.log('ok  a fill-in drags or taps in under a capped starter, a starter on the card is refused, a fill-in comes out, and fill-ins follow a reorder');
})();
