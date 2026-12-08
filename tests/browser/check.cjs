// Optional real-browser acceptance suite. Always use tests/browser/run.py.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const env = process.env;
const tmp = fs.realpathSync(env.TEST_TMP);
const disk = fs.realpathSync(env.QWC_STORAGE_DIR);
assert.match(path.basename(tmp), /^qwc-browser-/);
assert.equal(disk, path.join(tmp, 'storage'));
assert.equal(fs.realpathSync(env.QWC_DB_PATH), path.join(tmp, 'metadata.sqlite3'));
assert.match(env.TEST_URL, /^http:\/\/127\.0\.0\.1:\d+$/);
const stage = path.join(disk, '.qwc-internal');
const button = (root, name) => root.getByRole('button', { name, exact: true });
const user = env.QWC_OWNER_USERNAME, password = env.QWC_OWNER_PASSWORD;

async function login(p, pass = password) {
  await p.getByLabel('Логин', { exact: true }).fill(user);
  await p.getByLabel('Пароль', { exact: true }).fill(pass);
  await button(p, 'Войти').click();
}

async function main() {
  const browser = await chromium.launch({ executablePath: env.BROWSER || undefined });
  try {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const p = await ctx.newPage();
    p.setDefaultTimeout(7500);
    const errors = [];
    p.on('pageerror', e => errors.push(e.message));
    const file = n => p.locator('.file-name').filter({ has: p.getByText(n, { exact: true }) });
    const dialog = p.getByRole('dialog');
    const action = async (n, a) => {
      await button(p, 'Действия: ' + n).click();
      await button(p.locator('.context-menu'), a).click();
    };
    const submit = async (a, value) => {
      if (value !== undefined) await dialog.getByRole('textbox').fill(value);
      await button(dialog, a).click();
      await dialog.waitFor({ state: 'hidden' });
    };
    const goto = async name => p.getByRole('link', { name, exact: true }).click();
    const upload = (...inputs) => p.locator('input[type=file]').setInputFiles(inputs);
    const select = n => p.getByRole('checkbox', { name: 'Выбрать ' + n, exact: true }).check();
    const payload = (name, buffer) => ({ name, buffer, mimeType: 'application/octet-stream' });

    await p.goto(env.TEST_URL + '/#settings');
    await button(p, 'Войти').waitFor();
    assert.equal(await p.locator('main').count(), 0);
    await login(p, 'incorrect');
    await p.getByText('Неверный логин или пароль.').waitFor();
    await login(p);
    await p.getByText('Информация о сервере').waitFor();
    await button(p, 'Сетка').click();
    await p.reload();
    assert.equal(await button(p, 'Сетка').getAttribute('aria-pressed'), 'true');
    assert.deepEqual(await p.evaluate(() => Object.keys(localStorage)), ['qwc:prefs']);
    await goto('Обзор');
    await p.getByText('Работает', { exact: true }).waitFor();
    assert.match(await p.locator('.storage-legend').innerText(), /Свободно/);
    await button(p, 'Открыть файлы').click();
    await p.getByText('Здесь пока пусто').waitFor();
    console.log('OK: protected routes, login, dashboard, persistent view');

    const target = 'Архив É %', a = 'Бета & тест.bin', b = 'alpha.txt', newA = 'Я файл.bin';
    const data = Buffer.from([255, 0, 3, 10, 4, 8]);
    await button(p, 'Новая папка').click();
    await submit('Создать', target);
    await file(target).waitFor();
    await upload(payload(a, data), payload(b, Buffer.from('hi')));
    await file(a).waitFor();
    await p.locator('.file-grid').waitFor();
    assert.deepEqual(fs.readFileSync(path.join(disk, a)), data);
    await button(p, 'Список').click();
    await p.locator('.file-list').waitFor();
    for (const field of ['size', 'date', 'name']) {
      await p.getByLabel('Сортировать', { exact: true }).selectOption(field);
      const actual = await p.locator('.file-name strong').allTextContents();
      const expected = [...actual].sort((x, y) => {
        const stat = x => fs.statSync(path.join(disk, x));
        const size = x => x === target ? 0 : stat(x).size;
        const diff = field === 'size' ? size(x)-size(y) : field === 'date' ?
          Math.floor(stat(x).mtimeMs)-Math.floor(stat(y).mtimeMs) : 0;
        return diff || x.localeCompare(y, 'ru', { numeric: true, sensitivity: 'base' });
      });
      assert.deepEqual(actual, expected);
    }
    await file(a).click({ button: 'right' });
    await button(p.locator('.context-menu'), 'Сведения').click();
    await dialog.getByText('6 Б').waitFor();
    await p.keyboard.press('Escape');
    const downloaded = p.waitForEvent('download');
    await action(a, 'Скачать');
    const d = await downloaded;
    assert.equal(d.suggestedFilename(), a);
    assert.deepEqual(fs.readFileSync(await d.path()), data);
    await upload(payload(a, Buffer.from('replacement')));
    await p.getByRole('alert').filter({ hasText: /уже существует/ }).waitFor();
    assert.deepEqual(fs.readFileSync(path.join(disk, a)), data);
    await action(a, 'Переименовать');
    await submit('Сохранить', newA);
    await file(newA).waitFor();
    assert(!fs.existsSync(path.join(disk, a)));
    await action(newA, 'Копировать');
    await submit('Копировать', target);
    assert.deepEqual(fs.readFileSync(path.join(disk, target, newA)), data);
    await select(b);
    await select(newA);
    await button(p.locator('.selection-bar'), 'Копировать').click();
    await submit('Копировать', target);
    await p.getByText(/Выполнено: 1\. Не удалось:/).waitFor();
    assert.equal(fs.readFileSync(path.join(disk, target, b), 'utf8'), 'hi');
    await file(target).click();
    await file(b).waitFor();
    await select(b);
    await select(newA);
    await button(p.locator('.selection-bar'), 'Удалить').click();
    await button(dialog, 'Отмена').click();
    assert(fs.existsSync(path.join(disk, target, b)));
    await button(p.locator('.selection-bar'), 'Удалить').click();
    await submit('Удалить');
    await p.getByText('Здесь пока пусто').waitFor();
    await button(p, 'Все файлы').click();
    await select(b);
    await select(newA);
    await button(p.locator('.selection-bar'), 'Переместить').click();
    await submit('Переместить', target);
    assert(!fs.existsSync(path.join(disk, newA)));
    await p.getByLabel('Поиск файлов в текущей папке').fill('ФАЙЛ');
    await p.locator('.file-name small').getByText(`${target}/${newA}`, { exact: true }).waitFor();
    await p.getByLabel('Поиск файлов в текущей папке').fill('');
    await file(target).waitFor();
    console.log('OK: mkdir, upload, sort/list/grid, metadata, download bytes, 409, rename/copy/move/delete, batch, search');

    const dt = await p.evaluateHandle(() => {
      const dt = new DataTransfer();
      dt.items.add(new File(['drop-test'], 'drop.txt'));
      return dt;
    });
    await p.locator('.files-page').dispatchEvent('dragover', { dataTransfer: dt });
    await p.getByText('Отпустите файлы, чтобы загрузить').waitFor();
    await p.locator('.files-page').dispatchEvent('drop', { dataTransfer: dt });
    await file('drop.txt').waitFor();
    assert.equal(fs.readFileSync(path.join(disk, 'drop.txt'), 'utf8'), 'drop-test');
    const cdp = await ctx.newCDPSession(p);
    await cdp.send('Network.enable');
    await cdp.send('Network.emulateNetworkConditions', {
      offline: false, latency: 5, downloadThroughput: -1, uploadThroughput: 256 * 1024,
    });
    const big = path.join(tmp, 'cancel.bin');
    fs.closeSync(fs.openSync(big, 'wx'));
    fs.truncateSync(big, 8*1024*1024);
    await p.locator('input[type=file]').setInputFiles(big);
    await p.waitForFunction(() => {
      const percent = Number(document.querySelector('[aria-label="Передано"]')?.getAttribute('aria-valuenow'));
      return percent > 0 && percent < 100;
    });
    assert(fs.readdirSync(stage, { recursive: true }).some(f => path.basename(f) === 'part-0'));
    await button(p, 'Отменить загрузку').click();
    await p.getByText(/Загрузка отменена/).waitFor();
    await cdp.detach();
    const end = Date.now()+5000;
    while (fs.readdirSync(stage).length && Date.now()<end) await new Promise(r=>setTimeout(r,25));
    assert.deepEqual(fs.readdirSync(stage), []);
    assert(!fs.existsSync(path.join(disk, 'cancel.bin')));
    console.log('OK: drop event, real in-flight XHR progress and cancellation, cleaned storage');

    for (const width of [320, 360, 390]) {
      const m = await browser.newContext({ viewport: { width, height: 740 }, isMobile: true, hasTouch: true });
      await m.addCookies(await ctx.cookies());
      const tab = await m.newPage();
      await tab.goto(env.TEST_URL + '/#files');
      await tab.locator('.file-item').first().waitFor();
      assert(await tab.locator('.bottom-nav').isVisible());
      assert(await tab.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await button(tab, 'Действия: drop.txt').tap();
      await button(tab.locator('.context-menu'), 'Сведения').tap();
      await tab.getByRole('dialog').getByText('9 Б').waitFor();
      await m.close();
    }
    // Only the isolated fixture DB verified above is modified; no cookie value is read.
    execFileSync(process.env.QWC_TEST_PYTHON || 'python3', ['-c',
      'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); assert c.execute("UPDATE sessions SET expires_at=0").rowcount; c.commit(); c.close()',
      env.QWC_DB_PATH]);
    await p.getByLabel('Поиск файлов в текущей папке').fill('drop');
    await p.getByText(/Сессия завершилась/).waitFor();
    await login(p);
    await file(target).waitFor();
    await goto('Настройки');
    await button(p, 'Выйти из аккаунта').click();
    await button(p, 'Войти').waitFor();
    assert.equal((await ctx.cookies()).length, 0);
    await p.reload();
    await button(p, 'Войти').waitFor();
    assert.deepEqual(errors, []);
    console.log('OK: three touch viewports, session expiry, re-login and logout');
  } finally { await browser.close(); }
}
main().catch(e => { console.error(e.message); process.exitCode = 1; });
