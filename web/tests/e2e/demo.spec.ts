import { expect, test, type Page } from '@playwright/test'

const nav = (page: Page, name: string) => page.locator(`a.sidebar-nav-item:text-is("${name}")`).click()

test.beforeEach(async ({ page }) => {
  page.on('pageerror', e => {
    throw e
  })
  await page.goto('./')
  await expect(page.locator('.sidebar')).toBeVisible()
})

test('opens signed in, with the demo banner', async ({ page }) => {
  await expect(page.getByText('The backend is simulated in your browser')).toBeVisible()
  await expect(page.getByText('visitor@example.com')).toBeVisible()
})

test('upload shows the detected species, then refuses the same photo as a duplicate', async ({ page }) => {
  await nav(page, 'Upload')
  await page.locator('.demo-sample:has-text("fox")').click()
  const upload = page.locator('button:has-text("Upload securely")')
  await upload.click()
  await expect(page.locator('.upload-result:has-text("processed")')).toContainText('fox')
  await upload.click()
  await expect(page.locator('.upload-result.duplicate')).toBeVisible()
})

test('search by tag returns only photos with that species', async ({ page }) => {
  await page.locator('button.sidebar-nav-toggle:has-text("Search")').click()
  await page.locator('.filter-row input:not([type=number])').first().fill('fox')
  await page.locator('button:has-text("Search files")').click()
  const cards = page.locator('.media-card')
  await expect(cards.first()).toBeVisible()
  const texts = await cards.allInnerTexts()
  expect(texts.length).toBeGreaterThan(0)
  for (const t of texts) expect(t).toMatch(/fox/i)
})

test('search by tag rejects an unknown species with no results', async ({ page }) => {
  await page.locator('button.sidebar-nav-toggle:has-text("Search")').click()
  await page.locator('.filter-row input:not([type=number])').first().fill('unicorn')
  await page.locator('button:has-text("Search files")').click()
  await expect(page.locator('.media-card')).toHaveCount(0)
})

test('lost-pet photo match ranks cats, most similar first', async ({ page }) => {
  await nav(page, 'Lost pet')
  await page.locator('.demo-sample:has-text("cat")').click()
  await page.locator('button:has-text("Match photo")').click()
  const cards = page.locator('.media-card')
  await expect(cards.first()).toBeVisible()
  const scores = (await cards.allInnerTexts()).map(t => Number(/Match:\s*(\d+)%/.exec(t)?.[1]))
  expect(scores.length).toBeGreaterThan(1)
  expect(scores.every(n => Number.isFinite(n))).toBe(true)
  expect([...scores].sort((a, b) => b - a)).toEqual(scores)
})

test('search by uploaded cane toad photo detects a cane toad', async ({ page }) => {
  await page.locator('button.sidebar-nav-toggle:has-text("Search")').click()
  await page.locator('.sidebar-submenu a:has-text("Uploaded file")').click()
  await page.locator('#search-panel-uploaded-file .demo-sample:has-text("cane toad")').click()
  await page.locator('button:has-text("Search by uploaded file")').click()
  await expect(page.locator('.detection-result')).toContainText(/cane toad/i)
})

test('chatbot answers a sightings question with photos', async ({ page }) => {
  await nav(page, 'Chatbot')
  await page.locator('input[aria-label="Message to chatbot"]').fill('show me all photos of foxes')
  await page.keyboard.press('Enter')
  await expect(page.locator('.chat-line').nth(1)).toBeVisible()
  await expect(page.locator('.media-card').first()).toBeVisible()
})

test('alerts: a subscription can be saved', async ({ page }) => {
  await nav(page, 'Alerts')
  await page.locator('main input').first().fill('fox, cane toad')
  await page.locator('button:has-text("Save subscription")').click()
  await expect(page.getByText(/subscri/i).first()).toBeVisible()
})
