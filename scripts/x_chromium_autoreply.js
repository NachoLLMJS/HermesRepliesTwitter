#!/usr/bin/env node
/*
  Post an X/Twitter reply through a dedicated Chromium profile using the web UI.

  Safety defaults:
  - Opens the composer in dry-run mode by default.
  - Requires --post to actually click the final Reply/Post button.
  - Refuses placeholder/test ids.
  - Stores only local tweet ids/text in a duplicate-protection log.
  - Does not use X API credentials.
  - Never commit your Chromium profile directory; it contains login cookies.
*/
const fs = require('fs');
const path = require('path');
const cp = require('child_process');
const { chromium } = require('playwright-core');

const TARGET_HANDLE = (process.env.X_TARGET_HANDLE || 'YOUR_HANDLE').replace(/^@/, '');
const STATE_DIR = process.env.X_REPLY_STATE_DIR || path.join(process.env.HOME || process.cwd(), '.x-reply-agent');
const PROFILE = process.env.X_CHROMIUM_PROFILE || path.join(STATE_DIR, 'chromium-profile');
const LOG = process.env.X_AUTOREPLY_LOG || path.join(STATE_DIR, 'x_autoreplies_posted.json');
const CHROMIUM = process.env.CHROMIUM_PATH || 'chromium';
const CDP_PORT = process.env.X_CHROMIUM_CDP_PORT || '9222';
const CDP = `http://127.0.0.1:${CDP_PORT}`;

function sleep(ms){ return new Promise(r => setTimeout(r, ms)); }
function arg(name){ const i = process.argv.indexOf(name); return i >= 0 ? process.argv[i+1] : null; }
function has(name){ return process.argv.includes(name); }
function extractId(url){ const m = String(url || '').match(/status\/(\d{8,25})/) || String(url || '').match(/^(\d{8,25})$/); return m ? m[1] : null; }
function loadLog(){ try { return JSON.parse(fs.readFileSync(LOG, 'utf8')); } catch { return {posted:{}}; } }
function saveLog(data){ fs.mkdirSync(path.dirname(LOG), {recursive:true}); fs.writeFileSync(LOG, JSON.stringify(data, null, 2)); }
function norm(s){ return String(s || '').replace(/\s+/g, ' ').trim().toLowerCase(); }

async function ensureComposerText(page, text){
  const wanted = text.trim();
  const textbox = page.locator('[data-testid="tweetTextarea_0"]').first();
  await textbox.waitFor({state:'visible', timeout:30000});
  for (let attempt=0; attempt<3; attempt++) {
    const existing = await textbox.innerText().catch(()=>'');
    if (norm(existing).includes(norm(wanted).slice(0, Math.min(40, norm(wanted).length)))) return;
    await textbox.click({force:true});
    await page.keyboard.press(process.platform === 'darwin' ? 'Meta+A' : 'Control+A');
    await page.keyboard.type(wanted, {delay:2});
    await page.waitForTimeout(600);
  }
  const finalText = await textbox.innerText().catch(()=>'');
  if (!norm(finalText).includes(norm(wanted).slice(0, Math.min(40, norm(wanted).length)))) {
    throw new Error('could not fill reply composer text');
  }
}

async function clickComposerPostButton(page){
  for (const selector of ['[data-testid="tweetButton"]', '[data-testid="tweetButtonInline"]']) {
    const candidates = page.locator(selector);
    const count = await candidates.count().catch(()=>0);
    for (let i=0; i<count; i++) {
      const btn = candidates.nth(i);
      const info = await btn.evaluate(el => {
        const r = el.getBoundingClientRect();
        return { text: (el.innerText || '').trim(), disabled: el.getAttribute('aria-disabled') === 'true' || el.disabled === true, visible: r.width > 0 && r.height > 0, y: r.y };
      }).catch(()=>null);
      if (!info || info.disabled || !info.visible) continue;
      if (info.y < 40 && selector.includes('Inline')) continue;
      await btn.scrollIntoViewIfNeeded().catch(()=>{});
      await page.waitForTimeout(300);
      try { await btn.click({timeout:5000}); } catch { await btn.evaluate(el => el.click()); }
      return info;
    }
  }
  throw new Error('no enabled Reply/Post button found');
}

async function ensureChrome(){
  try { await fetch(CDP + '/json/version', {signal: AbortSignal.timeout(800)}); return; } catch {}
  fs.mkdirSync(PROFILE, {recursive:true});
  const child = cp.spawn(CHROMIUM, [
    `--user-data-dir=${PROFILE}`,
    `--remote-debugging-port=${CDP_PORT}`,
    '--remote-debugging-address=127.0.0.1',
    '--new-window',
    'https://x.com/home'
  ], {detached:true, stdio:'ignore'});
  child.unref();
  for (let i=0; i<40; i++) {
    try { await fetch(CDP + '/json/version', {signal: AbortSignal.timeout(800)}); return; } catch { await sleep(500); }
  }
  throw new Error(`Chromium CDP did not start on 127.0.0.1:${CDP_PORT}. Set CHROMIUM_PATH if needed.`);
}

async function main(){
  const statusOnly = has('--status');
  const doPost = has('--post');
  const url = arg('--url');
  const text = arg('--text');

  await ensureChrome();
  const browser = await chromium.connectOverCDP(CDP);
  const context = browser.contexts()[0] || await browser.newContext();

  if (statusOnly) {
    const page = await context.newPage();
    await page.goto('https://x.com/home', {waitUntil:'domcontentloaded', timeout:30000});
    await page.waitForTimeout(3000);
    const loc = page.url();
    const body = await page.locator('body').innerText({timeout:5000}).catch(()=>'');
    const loggedIn = !/login|flow\/login/i.test(loc) && /Home|For you|Following|Post/i.test(body);
    console.log(JSON.stringify({ok:true, loggedIn, targetHandle: TARGET_HANDLE, url: loc, hint: loggedIn ? 'ready' : 'login needed in Chromium window'}, null, 2));
    await page.close().catch(()=>{});
    await browser.close();
    return;
  }

  const id = extractId(url);
  if (!id) throw new Error('could not extract a valid X status id from --url');
  if (id === '1234567890' || /^(0+|1+|9+)$/.test(id)) throw new Error('refusing placeholder/test tweet id');
  if (!text || text.trim().length < 8) throw new Error('reply text too short/empty');
  if (text.length > 280) throw new Error('reply text is over 280 chars');

  const log = loadLog();
  if (log.posted[id]) {
    console.log(JSON.stringify({ok:false, skipped:true, reason:'already posted for this tweet id', id, previous:log.posted[id]}, null, 2));
    await browser.close();
    return;
  }

  const intent = 'https://x.com/intent/tweet?' + new URLSearchParams({in_reply_to:id, text:text.trim()}).toString();
  const page = await context.newPage();
  await page.goto(intent, {waitUntil:'domcontentloaded', timeout:45000});
  await page.waitForTimeout(5000);

  const current = page.url();
  const bodyText = await page.locator('body').innerText({timeout:10000}).catch(()=>'');
  if (/login|flow\/login/i.test(current) || /Log in to X|Sign in to X/i.test(bodyText)) {
    throw new Error('not logged in. Log into X in the Chromium window first, then retry.');
  }

  await ensureComposerText(page, text);

  if (!doPost) {
    console.log(JSON.stringify({ok:true, dryRun:true, id, intent, message:'composer opened but not posted. pass --post to click the button.'}, null, 2));
    await page.close().catch(()=>{});
    await browser.close();
    return;
  }

  const clicked = await clickComposerPostButton(page);
  await page.waitForTimeout(8000);
  const after = page.url();
  const afterText = await page.locator('body').innerText({timeout:5000}).catch(()=>'');
  if (/Something went wrong|Try again|failed|error/i.test(afterText)) {
    throw new Error('X showed an error after clicking post');
  }

  log.posted[id] = {url, text:text.trim(), posted_at:new Date().toISOString(), after};
  saveLog(log);
  console.log(JSON.stringify({ok:true, posted:true, id, url, text:text.trim(), clicked, after}, null, 2));
  await page.close().catch(()=>{});
  await browser.close();
}

main().catch(err => { console.error(JSON.stringify({ok:false, error:String(err.message || err)}, null, 2)); process.exit(1); });
