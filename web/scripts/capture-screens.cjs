/**
 * Captures the README screenshots from the real web UI, with the backend mocked in the browser.
 *
 * No cloud account is touched: Playwright intercepts every request the UI makes to Cognito, the AWS API, the
 * Google Cloud search service and S3, and answers with fixtures. The pages, layout and logic are the real ones;
 * the data (species, tags, matches) is made up to match what the system returns, using openly licensed photos.
 *
 *   cd web
 *   VITE_AWS_REGION=ap-southeast-2 VITE_COGNITO_USER_POOL_ID=ap-southeast-2_demo VITE_COGNITO_WEB_CLIENT_ID=democlient \
 *   VITE_AWS_API_URL=https://api.mock.test/dev VITE_GCP_API_URL=https://gcp.mock.test npm run build
 *   npx vite preview --port 4173 &
 *   SHOTS_DIR=<folder with thumbs/ and picked.json> OUT_DIR=../docs/images node scripts/capture-screens.cjs
 *
 * Needs Playwright (`npm i -g playwright`) and `picked.json`, a map of species -> photo ids, with a 256 px
 * thumbnail for each id in thumbs/.
 */
const fs = require('fs')
const path = require('path')
const { chromium } = require('playwright')

const BASE = 'http://localhost:4173'
const SHOTS = process.env.SHOTS_DIR
const OUT = process.env.OUT_DIR || 'docs/images'
const picked = JSON.parse(fs.readFileSync(path.join(SHOTS, 'picked.json')))
const CLIENT = 'democlient'
const EMAIL = 'ada@example.com'

const b64 = o => Buffer.from(JSON.stringify(o)).toString('base64url')
const jwt = claims => `${b64({ alg: 'RS256', typ: 'JWT' })}.${b64(claims)}.signature`
const exp = Math.floor(Date.now() / 1000) + 6 * 3600
const common = { sub: '00000000-demo', iss: 'https://cognito-idp.ap-southeast-2.amazonaws.com/ap-southeast-2_demo', exp, iat: exp - 900, client_id: CLIENT }

const sha = id => id.padStart(64, '0')
const media = 'https://ecoguard-media.s3.ap-southeast-2.amazonaws.com'   // a made-up bucket name
const file = (id, species, count = 1, hoursAgo = 3) => ({
  sha256: sha(id), fileType: 'image', tags: { [species]: count },
  fileUrl: `${media}/images/${sha(id)}.jpg`, thumbnailUrl: `${media}/thumbnails/${sha(id)}.jpg`,
  fileSignedUrl: `${media}/orig/${id}.jpg`, thumbnailSignedUrl: `${media}/thumb/${id}.jpg`, previewUrl: `${media}/thumb/${id}.jpg`,
  createdAt: new Date(Date.now() - hoursAgo * 3600e3).toISOString(),
})
const foxes = picked.fox.map((id, i) => file(id, 'fox', 1, 2 + i * 7))
const cats = [picked.cat[1], picked.cat[2], picked.cat[0]].map((id, i) => file(id, 'cat', 1, 5 + i * 20))   // ginger, tabby, dark

const json = (route, body, status = 200) => route.fulfill({
  status, contentType: 'application/json', body: JSON.stringify(body),
  headers: { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*', 'access-control-allow-methods': '*' },
})

async function mock(page) {
  await page.addInitScript(([client, user, access, id]) => {
    const p = `CognitoIdentityServiceProvider.${client}`
    localStorage.setItem(`${p}.LastAuthUser`, user)
    localStorage.setItem(`${p}.${user}.accessToken`, access)
    localStorage.setItem(`${p}.${user}.idToken`, id)
    localStorage.setItem(`${p}.${user}.refreshToken`, 'refresh')
    localStorage.setItem(`${p}.${user}.clockDrift`, '0')
  }, [CLIENT, 'ada', jwt({ ...common, token_use: 'access', username: 'ada' }), jwt({ ...common, token_use: 'id', email: EMAIL, email_verified: true })])

  await page.route('https://cognito-idp.ap-southeast-2.amazonaws.com/**', route => route.fulfill({
    status: 200, contentType: 'application/x-amz-json-1.1',
    body: JSON.stringify({ Username: 'ada', UserAttributes: [{ Name: 'email', Value: EMAIL }, { Name: 'email_verified', Value: 'true' }, { Name: 'given_name', Value: 'Ada' }] }),
  }))
  await page.route(`${media}/**`, route => {
    const m = route.request().url().match(/\/(?:thumb|orig)\/(\d+)\.jpg/)
    if (route.request().method() === 'PUT') return route.fulfill({ status: 200, headers: { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*' } })
    if (route.request().method() === 'OPTIONS') return route.fulfill({ status: 204, headers: { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*', 'access-control-allow-methods': '*' } })
    const f = m && path.join(SHOTS, 'thumbs', `${m[1]}.jpg`)
    return f && fs.existsSync(f) ? route.fulfill({ status: 200, contentType: 'image/jpeg', body: fs.readFileSync(f), headers: { 'access-control-allow-origin': '*' } }) : route.fulfill({ status: 404 })
  })
  await page.route('https://api.mock.test/**', async route => {
    const req = route.request(), url = new URL(req.url()), p = url.pathname.replace('/dev', '')
    if (req.method() === 'OPTIONS') return route.fulfill({ status: 204, headers: { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*', 'access-control-allow-methods': '*' } })
    const body = req.postData() ? JSON.parse(req.postData()) : {}
    if (p === '/uploads' && req.method() === 'POST') return json(route, { duplicate: false, uploadUrl: `${media}/upload`, method: 'PUT', headers: {}, key: 'images/x.jpg', fileUrl: `${media}/images/${body.sha256}.jpg`, expiresIn: 900 }, 201)
    if (p.startsWith('/uploads/')) return json(route, { sha256: p.split('/')[2], status: 'READY', tags: { fox: 1 } })
    if (p === '/query/tags') return json(route, { query: body, count: foxes.length, files: foxes })
    if (p === '/chat') return json(route, {
      intent: 'FindSightings', state: 'Fulfilled', files: foxes,
      messages: [`I found ${foxes.length} files with foxes in the last 7 days:\n` + foxes.map((f, i) => `${i + 1}. image (1 fox) ${f.fileUrl}`).join('\n')],
    })
    if (p === '/subscriptions') return json(route, { email: EMAIL, species: ['fox', 'cane toad'], status: 'confirmed' })
    return json(route, { message: 'not mocked' }, 404)
  })
  await page.route('https://gcp.mock.test/**', route => {
    if (route.request().method() === 'OPTIONS') return route.fulfill({ status: 204, headers: { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*', 'access-control-allow-methods': '*' } })
    const scores = [0.97, 0.71, 0.52]
    const matches = cats.concat(picked.dog.slice(0, 0).map(id => file(id, 'dog'))).map((f, i) => ({ score: scores[i], file: f, pet: { species: 'cat', colour: 'ginger', breed: 'domestic shorthair' } }))
    return json(route, { pet: { species: 'cat', colour: 'ginger', breed: 'domestic shorthair' }, days: 30, count: matches.length, matches })
  })
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true })
  const browser = await chromium.launch()
  const page = await (await browser.newContext({ viewport: { width: 1360, height: 1180 }, deviceScaleFactor: 1.25 })).newPage()
  page.on('pageerror', e => console.log('PAGE ERROR', e.message))
  await mock(page)
  const shot = async (name, focus, block = 'end') => {
    if (focus) await page.evaluate(([sel, b]) => document.querySelector(sel)?.scrollIntoView({ block: b }), [focus, block])
    await page.waitForTimeout(900)
    await page.screenshot({ path: path.join(OUT, name) })
    console.log('saved', name)
  }

  // 1. Upload: choose a photo, upload, and see the server's verdict
  await page.goto(`${BASE}/upload`)
  await page.setInputFiles('input[type=file]', path.join(SHOTS, 'thumbs', `${picked.fox[0]}.jpg`))
  await page.click('button[type=submit]')
  await page.waitForSelector('.upload-result:has-text("processed")', { timeout: 20000 })
  await shot('upload.png')

  // 2. Search by tags
  await page.goto(`${BASE}/search?tab=tags`)
  await page.fill('.filter-row input[type=text], .filter-row input:not([type=number])', 'fox')
  await page.click('button:has-text("Search files")')
  await page.waitForSelector('.media-card', { timeout: 10000 })
  await shot('search.png', '.media-grid')

  // 3. Lost pet: search by photo
  await page.goto(`${BASE}/lost-pet`)
  await page.setInputFiles('input[type=file]', path.join(SHOTS, 'thumbs', `${picked.cat[1]}.jpg`))   // the missing ginger cat
  await page.click('button:has-text("Match photo")')
  await page.waitForSelector('.media-card', { timeout: 10000 })
  await shot('lost-pet.png', '.media-grid')

  // 4. Chatbot
  await page.goto(`${BASE}/chat`)
  await page.fill('input[aria-label="Message to chatbot"]', 'show me all photos of foxes spotted in the last 7 days')
  await page.keyboard.press('Enter')
  await page.waitForSelector('.chat-line:nth-child(2)', { timeout: 10000 })
  await shot('chatbot.png', '.chat-log', 'start')

  // 5. Alerts
  await page.goto(`${BASE}/subscriptions`)
  await page.click('button:has-text("Load current subscription")')
  await page.waitForTimeout(500)
  await shot('alerts.png')
  await browser.close()
}
main().catch(e => { console.error(e); process.exit(1) })
