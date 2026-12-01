/**
 * Records the walkthrough video of the demo (docs/video/ecoguard-demo.mp4).
 *
 * It drives the published demo in a real browser like a person would (smooth mouse, typing, pauses) and burns
 * captions into the page, so the video needs no narration. The backend in the demo is simulated in the browser; the
 * captions say so.
 *
 *   DEMO_URL=https://vlucaschen.github.io/Aussie-Ecoguard/demo/ OUT_DIR=/tmp/video node web/scripts/record-demo-video.cjs
 *   ffmpeg -i /tmp/video/*.webm -c:v libx264 -crf 25 -preset slow -pix_fmt yuv420p -movflags +faststart docs/video/ecoguard-demo.mp4
 */
const { chromium } = require('playwright')

const DEMO = process.env.DEMO_URL || 'https://vlucaschen.github.io/Aussie-Ecoguard/demo/'
const OUT = process.env.OUT_DIR || 'video'
const wait = ms => new Promise(r => setTimeout(r, ms))

const OVERLAY = `
(() => { const init = () => {
  const css = document.createElement('style')
  css.textContent = \`
    #cap{position:fixed;left:50%;top:46px;transform:translateX(-50%);max-width:1040px;z-index:2147483647;
      background:rgba(10,24,19,.92);color:#fff;padding:14px 26px;border-radius:12px;font:600 23px/1.35 -apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
      text-align:center;box-shadow:0 10px 30px rgba(0,0,0,.35);transition:opacity .35s;opacity:0;pointer-events:none}
    #cap small{display:block;font-weight:400;font-size:17px;opacity:.8;margin-top:4px}
    #cur{position:fixed;width:22px;height:22px;border-radius:50%;background:rgba(255,196,0,.9);border:2px solid #fff;z-index:2147483647;
      pointer-events:none;transform:translate(-50%,-50%);box-shadow:0 2px 8px rgba(0,0,0,.4);left:-50px;top:-50px}
    #cur.down{transform:translate(-50%,-50%) scale(.7)}\`
  document.head.appendChild(css)
  const cap = document.createElement('div'); cap.id = 'cap'; document.body.appendChild(cap)
  const cur = document.createElement('div'); cur.id = 'cur'; document.body.appendChild(cur)
  window.__cap = (t, s) => { cap.innerHTML = t ? t + (s ? '<small>' + s + '</small>' : '') : ''; cap.style.opacity = t ? 1 : 0 }
  addEventListener('mousemove', e => { cur.style.left = e.clientX + 'px'; cur.style.top = e.clientY + 'px' }, true)
  addEventListener('mousedown', () => cur.classList.add('down'), true)
  addEventListener('mouseup', () => cur.classList.remove('down'), true)
}
 if (document.body) init(); else document.addEventListener('DOMContentLoaded', init) })()`

const CARD = (title, lines) => `<!doctype html><meta charset="utf-8"><body style="margin:0;height:100vh;background:#0f2f24;color:#e6f3ec;
  font-family:-apple-system,'Segoe UI',Inter,Roboto,Helvetica,Arial,sans-serif;display:flex;flex-direction:column;justify-content:center;padding:0 110px">
  <div style="font-size:20px;letter-spacing:.1em;text-transform:uppercase;opacity:.7">Multi-cloud serverless · computer vision</div>
  <div style="font-size:78px;font-weight:700;line-height:1.05;margin:14px 0 22px;color:#fff;letter-spacing:-.02em">${title}</div>
  ${lines.map(l => `<div style="font-size:30px;line-height:1.5;opacity:.92">${l}</div>`).join('')}</body>`

async function main() {
  const browser = await chromium.launch()
  const context = await browser.newContext({
    viewport: { width: 1280, height: 720 }, recordVideo: { dir: OUT, size: { width: 1280, height: 720 } },
  })
  await context.addInitScript(OVERLAY)
  const page = await context.newPage()
  page.on('pageerror', e => console.log('PAGE ERROR', e.message))
  const cap = async (t, s) => { await page.evaluate(([a, b]) => window.__cap && window.__cap(a, b), [t, s]) }
  const glide = async locator => {
    const box = await locator.boundingBox()
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 28 })
    await wait(250)
  }
  const click = async locator => { await glide(locator); await locator.click(); await wait(350) }
  const type = async (locator, text) => { await click(locator); await page.keyboard.type(text, { delay: 65 }) }
  const show = async selector => { await page.evaluate(s => document.querySelector(s)?.scrollIntoView({ block: 'center', behavior: 'smooth' }), selector); await wait(900) }

  // Title card
  await page.setContent(CARD('Aussie EcoGuard', ['Which animals are on camera?', 'A 90-second tour of the live demo']))
  await wait(3200)

  await page.goto(DEMO)
  await page.waitForSelector('.sidebar')
  await wait(900)
  await cap('The demo runs the real web UI', 'The backend is simulated in the browser. The tags come from the real detector.')
  await wait(4200)

  // 1. Upload
  await click(page.locator('a.sidebar-nav-item:text-is("Upload")'))
  await cap('1. Upload a photo', 'Hashed in the browser (SHA-256), then sent straight to S3 with a presigned URL')
  await wait(2200)
  await click(page.locator('.demo-sample:has-text("fox")'))
  await wait(900)
  await click(page.locator('button:has-text("Upload securely")'))
  await page.waitForSelector('.upload-result:has-text("processed")', { timeout: 20000 })
  await cap('The server checks the file and reports what it found', 'Detected: fox × 1')
  await wait(3200)
  await click(page.locator('button:has-text("Upload securely")'))
  await page.waitForSelector('.upload-result.duplicate', { timeout: 10000 })
  await cap('The same photo again is refused as a duplicate', 'The S3 key is the content hash, and a conditional write makes the check atomic')
  await wait(4200)

  // 2. Search by tag
  await click(page.locator('button.sidebar-nav-toggle:has-text("Search")'))
  await wait(700)
  await cap('2. Search by species and count', 'Tag queries are key-range lookups on an index, not table scans')
  await type(page.locator('.filter-row input:not([type=number])').first(), 'fox')
  await click(page.locator('button:has-text("Search files")'))
  await page.waitForSelector('.media-card')
  await show('.media-grid')
  await wait(3600)

  // 3. Lost pet
  await click(page.locator('a.sidebar-nav-item:text-is("Lost pet")'))
  await cap('3. Find a lost pet by photo', 'CLIP embeddings plus colour and breed, ranked against recent public sightings')
  await wait(2200)
  await click(page.locator('.demo-sample:has-text("cat")'))
  await wait(600)
  await click(page.locator('button:has-text("Match photo")'))
  await page.waitForSelector('.media-card', { timeout: 10000 })
  await show('.media-grid')
  await cap('Most similar first', 'Private files never appear in lost-pet search')
  await wait(4600)

  // 4. Search by uploaded file
  await click(page.locator('button.sidebar-nav-toggle:has-text("Search")'))
  await click(page.locator('.sidebar-submenu a:has-text("Uploaded file")'))
  await cap('4. Search by an uploaded photo', 'The file is analysed in memory and never stored')
  await wait(2200)
  await click(page.locator('#search-panel-uploaded-file .demo-sample:has-text("cane toad")'))
  await wait(600)
  await click(page.locator('button:has-text("Search by uploaded file")'))
  await page.waitForSelector('.detection-result', { timeout: 10000 })
  await show('.detection-result')
  await cap('Cane toad found', 'SpeciesNet alone never names one. The CLIP second opinion lifts recall from 0% to 74%.')
  await wait(5200)

  // 5. Chatbot
  await click(page.locator('a.sidebar-nav-item:text-is("Chatbot")'))
  await cap('5. Ask the chatbot in plain English', 'Amazon Lex in the real system; a simple matcher in this demo')
  await wait(2200)
  await type(page.locator('input[aria-label="Message to chatbot"]'), 'show me all photos of foxes spotted in the last 7 days')
  await page.keyboard.press('Enter')
  await page.waitForSelector('.chat-line:nth-child(2)', { timeout: 10000 })
  await show('.media-grid')
  await wait(4200)

  // 6. Alerts
  await click(page.locator('a.sidebar-nav-item:text-is("Alerts")'))
  await cap('6. E-mail alerts by species', 'DynamoDB Streams to SNS with a per-species filter. Private files are never e-mailed.')
  await wait(2000)
  await type(page.locator('main input').first(), 'fox, cane toad')
  await click(page.locator('button:has-text("Save subscription")'))
  await wait(3600)
  await cap('')

  // End card
  await page.setContent(CARD('Measured, not just built', [
    'Cane toad recall <b style="color:#7ee2a8">0% → 74%</b> with the CLIP second opinion',
    'Cold start <b style="color:#7ee2a8">7 → 1 min</b> · 330+ tests · CI on every push',
    '<span style="opacity:.75">github.com/VLucasChen/Aussie-Ecoguard</span>',
  ]))
  await wait(5200)

  const video = page.video()
  await context.close()
  console.log('video:', await video.path())
  await browser.close()
}
main().catch(e => { console.error('FAIL', e.message); process.exit(1) })
