/**
 * Demo mode: an in-browser stand-in for the AWS API, the Google Cloud search service, Cognito and S3.
 *
 * It answers the same routes with the same response shapes as the real services, so every page of the UI runs
 * unchanged. The photos and their tags, colours, breeds and embeddings come from the real detector
 * (web/scripts/build-demo-data.py); the rules (AND tag queries, access checks, lost-pet ranking, bulk edits) are
 * ported from services/aws/common/python/eco_common. What it cannot do is run the models: a photo it has not seen
 * gets no tags, and says so.
 */

// Absolute, so links opened in a new tab (which starts at about:blank) still resolve.
const BASE = new URL(import.meta.env.BASE_URL, window.location.href).href
export const DEMO_API = 'https://api.demo.invalid/dev'
export const DEMO_SEARCH = 'https://search.demo.invalid'
const UPLOAD_HOST = 'https://upload.demo.invalid'
const BUCKET = 'https://ecoguard-media.s3.ap-southeast-2.amazonaws.com'
const USER = { sub: 'demo-user', email: 'visitor@example.com', given_name: 'Demo', family_name: 'Visitor' }
const TARGETS = ['fox', 'feral pig', 'cane toad', 'rabbit', 'cat', 'dog']
const PLURALS: Record<string, string> = {
  foxes: 'fox',
  'feral pigs': 'feral pig',
  pigs: 'feral pig',
  pig: 'feral pig',
  'cane toads': 'cane toad',
  toads: 'cane toad',
  toad: 'cane toad',
  rabbits: 'rabbit',
  cats: 'cat',
  dogs: 'dog',
}
const PLURAL_OF: Record<string, string> = {
  fox: 'foxes',
  'feral pig': 'feral pigs',
  'cane toad': 'cane toads',
  rabbit: 'rabbits',
  cat: 'cats',
  dog: 'dogs',
}
const COLOUR_SYNONYMS: Record<string, string> = {
  orange: 'ginger',
  red: 'ginger',
  gray: 'grey',
  gold: 'golden',
  yellow: 'golden',
  tortie: 'tortoiseshell',
  tuxedo: 'black and white',
}
const BREED_SYNONYMS: Record<string, string> = {
  lab: 'labrador retriever',
  labrador: 'labrador retriever',
  husky: 'siberian husky',
  staffy: 'staffordshire bull terrier',
  heeler: 'australian cattle dog',
  mixed: 'mixed breed',
  moggy: 'domestic shorthair',
}
const MAX_MATCHES = 20

type Probabilities = Record<string, number>
type Animal = {
  species: string
  score?: number
  bbox?: number[]
  colour?: string
  colours?: Probabilities
  breed?: string
  breeds?: Probabilities
  embedding?: string
}
type Fixture = {
  id: string
  sha256: string
  sample: boolean
  hoursAgo: number
  tags: Record<string, number>
  animals: Animal[]
  credit: { source: string; licence: string; attribution: string; taxon: string }
}
type Item = {
  sha256: string
  fileType: 'image'
  tags: Record<string, number>
  animals: Animal[]
  createdAt: string
  visibility: 'public' | 'private'
  owner: string
  photo: string
  thumb: string
  status: 'PENDING' | 'READY'
  note?: string
}

let fixtures: Fixture[] = []
const items = new Map<string, Item>()
let subscription: { species: string[]; status: string } = { species: [], status: 'none' }
let loading: Promise<void> | null = null
const ready = () =>
  (loading ??= (async () => {
    const response = await realFetch(`${BASE}demo/fixtures.json`)
    fixtures = ((await response.json()) as { photos: Fixture[] }).photos
    for (const [n, f] of fixtures.entries()) {
      if (f.sample) continue
      items.set(f.sha256, {
        sha256: f.sha256,
        fileType: 'image',
        tags: f.tags,
        animals: f.animals,
        status: 'READY',
        createdAt: new Date(Date.now() - f.hoursAgo * 3600e3).toISOString(),
        visibility: 'public',
        owner: n % 4 === 0 ? USER.sub : 'another-user', // some sightings are the visitor's own, to edit or delete
        photo: `${BASE}demo/photos/${f.id}.jpg`,
        thumb: `${BASE}demo/thumbs/${f.id}.jpg`,
      })
    }
  })())

export const samples = () =>
  ready().then(() =>
    fixtures
      .filter(f => f.sample)
      .map(f => ({
        id: f.id,
        label: Object.keys(f.tags)[0] || f.credit.taxon,
        url: `${BASE}demo/photos/${f.id}.jpg`,
        thumb: `${BASE}demo/thumbs/${f.id}.jpg`,
      })),
  )

// ------------------------------------------------------------------ helpers
let realFetch: typeof fetch = (...args) => fetch(...args)

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const wait = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))
const canView = (item: Item) => item.visibility === 'public' || item.owner === USER.sub
const fileUrl = (sha: string) => `${BUCKET}/images/${sha}.jpg`
const thumbUrl = (sha: string) => `${BUCKET}/thumbnails/${sha}.jpg`
const shaFromUrl = (url: string) => /\/(?:images|thumbnails)\/([0-9a-f]{64})\.[a-z0-9]+/.exec(String(url))?.[1] ?? null

function describe(item: Item) {
  return {
    sha256: item.sha256,
    fileType: item.fileType,
    fileUrl: fileUrl(item.sha256),
    thumbnailUrl: thumbUrl(item.sha256),
    tags: item.tags,
    createdAt: item.createdAt,
    fileSignedUrl: item.photo,
    thumbnailSignedUrl: item.thumb,
    previewUrl: item.thumb,
  }
}

function visible(): Item[] {
  return [...items.values()]
    .filter(i => i.status === 'READY' && canView(i))
    .sort((a, b) => b.createdAt.localeCompare(a.createdAt))
}

function withTags(query: Record<string, number>, from?: string, to?: string) {
  return visible().filter(
    i =>
      Object.entries(query).every(([tag, n]) => (i.tags[tag] ?? 0) >= n) &&
      (!from || i.createdAt >= from) &&
      (!to || i.createdAt < to),
  )
}

export function normaliseQuery(body: unknown): Record<string, number> | string {
  const query = Array.isArray(body) ? Object.fromEntries(body.map(name => [name, 1])) : body
  if (!query || typeof query !== 'object' || !Object.keys(query).length)
    return 'The query must be a JSON object such as {"fox": 2} or a list such as ["cat"].'
  const out: Record<string, number> = {}
  for (const [name, count] of Object.entries(query as Record<string, unknown>)) {
    const tag = String(name).trim().toLowerCase().replace(/\s+/g, ' ')
    if (!/^[a-z][a-z0-9 '-]{0,49}$/.test(tag)) return `Invalid tag name: '${name}'.`
    if (typeof count !== 'number' || !Number.isInteger(count) || count < 1 || count > 9999)
      return `The count for '${tag}' must be a whole number from 1 to 9999.`
    out[tag] = Math.max(out[tag] ?? 0, count)
  }
  return out
}

async function sha256Of(blob: Blob) {
  const digest = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer())
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
}

// ------------------------------------------------------------------ lost pets (ported from eco_common/search.py)
export function wantedWords(text: unknown, synonyms: Record<string, string>) {
  const words = String(text ?? '')
    .toLowerCase()
    .replace(/-/g, ' ')
    .split(/\s+/)
    .filter(Boolean)
    .join(' ')
  return words ? [...new Set([words, synonyms[words] ?? words])] : []
}
export function attributeScore(wanted: string[], choices: Probabilities | undefined, exact: boolean) {
  let best = 0
  for (const [label, p] of Object.entries(choices ?? {})) {
    if (p >= 0.1 && wanted.some(w => (exact ? w === label : label.includes(w)))) best = Math.max(best, p)
  }
  return best
}
export function decodeEmbedding(text: string) {
  const bytes = Uint8Array.from(atob(text), c => c.charCodeAt(0))
  const view = new DataView(bytes.buffer)
  const out: number[] = []
  for (let i = 0; i + 1 < bytes.length; i += 2) out.push(halfToFloat(view.getUint16(i, true)))
  return out
}
export function halfToFloat(h: number) {
  const s = h & 0x8000 ? -1 : 1,
    e = (h >> 10) & 0x1f,
    f = h & 0x3ff
  if (e === 0) return s * 2 ** -14 * (f / 1024)
  if (e === 31) return f ? NaN : s * Infinity
  return s * 2 ** (e - 15) * (1 + f / 1024)
}
export function overlap(a: Probabilities | undefined, b: Probabilities | undefined) {
  return Object.entries(a ?? {}).reduce((sum, [label, p]) => sum + (b && label in b ? Math.min(p, b[label]) : 0), 0)
}
export function imageScore(query: Animal, pet: Animal) {
  if (!query.embedding || !pet.embedding) return 0
  const q = decodeEmbedding(query.embedding),
    c = decodeEmbedding(pet.embedding)
  const cosine = q.reduce((sum, x, i) => sum + x * (c[i] ?? 0), 0)
  const similarity = Math.min(Math.max((cosine - 0.6) / 0.4, 0), 1)
  return 0.5 * similarity + 0.25 * overlap(query.breeds, pet.breeds) + 0.25 * overlap(query.colours, pet.colours)
}
function findLostPets(species: string | null, colour: unknown, breed: unknown, queryPet: Animal | null, days: number) {
  const since = new Date(Date.now() - days * 864e5).toISOString()
  const colours = wantedWords(colour, COLOUR_SYNONYMS),
    breeds = wantedWords(breed, BREED_SYNONYMS)
  const wantSpecies = queryPet?.species ?? species
  const matches: { item: Item; pet: Animal; score: number }[] = []
  for (const item of visible().filter(i => i.visibility === 'public' && i.createdAt >= since)) {
    let best: { pet: Animal; score: number } | null = null
    for (const pet of item.animals) {
      if (wantSpecies && pet.species !== wantSpecies) continue
      let score: number
      if (queryPet) score = imageScore(queryPet, pet)
      else {
        if (!pet.colours && (colours.length || breeds.length)) continue
        const scores = [
          colours.length ? attributeScore(colours, pet.colours, true) : null,
          breeds.length ? attributeScore(breeds, pet.breeds, false) : null,
        ].filter((s): s is number => s !== null)
        if (scores.some(s => s === 0)) continue
        if (!scores.length && !wantSpecies && !['cat', 'dog'].includes(pet.species)) continue
        score = scores.length ? scores.reduce((a, b) => a + b, 0) / scores.length : (pet.score ?? 0)
      }
      if (!best || score > best.score) best = { pet, score }
    }
    if (best) matches.push({ item, ...best })
  }
  matches.sort((a, b) => b.score - a.score || b.item.createdAt.localeCompare(a.item.createdAt))
  return matches.slice(0, MAX_MATCHES).map(m => ({
    score: Math.round(m.score * 1e4) / 1e4,
    file: describe(m.item),
    pet: { species: m.pet.species, colour: m.pet.colour, breed: m.pet.breed, bbox: m.pet.bbox ?? [] },
  }))
}

// ------------------------------------------------------------------ chatbot (a small stand-in for Lex)
export function speciesIn(text: string) {
  for (const [word, tag] of Object.entries(PLURALS)) if (new RegExp(`\\b${word}\\b`).test(text)) return tag
  return TARGETS.find(t => new RegExp(`\\b${t}\\b`).test(text)) ?? null
}
export function windowIn(text: string): [string | undefined, string, string] {
  const day = 864e5,
    now = Date.now(),
    start = new Date()
  start.setHours(0, 0, 0, 0)
  const recent = /\b(?:last|past)\s+(\d+)\s+(hour|day|week)s?\b/.exec(text)
  if (recent) {
    const n = Number(recent[1]),
      unit = { hour: 36e5, day, week: 7 * day }[recent[2] as 'hour' | 'day' | 'week']
    return [
      new Date(now - n * unit).toISOString(),
      new Date(now).toISOString(),
      `in the last ${n} ${recent[2]}${n === 1 ? '' : 's'}`,
    ]
  }
  if (/\byesterday\b/.test(text))
    return [new Date(start.getTime() - day).toISOString(), start.toISOString(), 'yesterday']
  if (/\btoday\b/.test(text)) return [start.toISOString(), new Date(now + 1).toISOString(), 'today']
  if (/\bthis week\b/.test(text))
    return [new Date(now - 7 * day).toISOString(), new Date(now).toISOString(), 'this week']
  return [undefined, new Date(now + 1).toISOString(), '']
}
function chat(message: string) {
  const text = message.toLowerCase()
  const lost = /\blost\b|\bmissing\b/.test(text)
  const species = speciesIn(text)
  if (lost && (species === 'cat' || species === 'dog')) {
    const colour = /\b(ginger|orange|black|white|grey|gray|tabby|brown|golden|cream|black and white)\b/.exec(text)?.[1]
    const matches = findLostPets(species, colour, null, null, 30)
    const lines = matches
      .slice(0, 10)
      .map(
        (m, i) =>
          `${i + 1}. ${[m.pet.colour, m.pet.breed].filter(Boolean).join(' ')}, match ${Math.round(m.score * 100)}% ${m.file.fileUrl}`,
      )
    return {
      intent: 'FindLostPet',
      files: matches.slice(0, 10).map(m => m.file),
      messages: [
        matches.length
          ? `I found ${matches.length} recent public sightings that could be your ${colour ? `${colour} ` : ''}${species}:\n${lines.join('\n')}`
          : `I found no recent public sightings of a ${colour ? `${colour} ` : ''}${species}.`,
      ],
    }
  }
  const [from, to, phrase] = windowIn(text)
  if (/\bupload/.test(text) && !species) {
    const files = visible().filter(i => (!from || i.createdAt >= from) && i.createdAt < to)
    const when = phrase || 'in the last 7 days'
    const list = files.slice(0, 10).map(
      (f, i) =>
        `${i + 1}. image (${
          Object.entries(f.tags)
            .map(([t, n]) => `${n} ${n > 1 ? (PLURAL_OF[t] ?? t) : t}`)
            .join(', ') || 'no tags'
        }) ${fileUrl(f.sha256)}`,
    )
    return {
      intent: 'FindUploads',
      files: files.slice(0, 10).map(describe),
      messages: [
        files.length
          ? `${files.length} ${files.length === 1 ? 'file was' : 'files were'} uploaded ${when}:\n${list.join('\n')}`
          : `Nothing was uploaded ${when}.`,
      ],
    }
  }
  if (species) {
    const count = Number(/\bat least (\d+)\b/.exec(text)?.[1] ?? 1)
    const files = withTags({ [species]: count }, from, to)
    const name = PLURAL_OF[species] ?? species
    const list = files
      .slice(0, 10)
      .map(
        (f, i) => `${i + 1}. image (${f.tags[species]} ${f.tags[species] > 1 ? name : species}) ${fileUrl(f.sha256)}`,
      )
    return {
      intent: 'FindSightings',
      files: files.slice(0, 10).map(describe),
      messages: [
        files.length
          ? `I found ${files.length} file${files.length > 1 ? 's' : ''} with ${count > 1 ? `at least ${count} ` : ''}${name}${phrase ? ` ${phrase}` : ''}:\n${list.join('\n')}`
          : `I found no ${name}${phrase ? ` ${phrase}` : ''}.`,
      ],
    }
  }
  return {
    intent: 'FallbackIntent',
    files: [],
    messages: [
      'I can find sightings, e.g. "show me all photos of foxes spotted in the last 7 days" or "find photos with at least 2 feral pigs", and help find lost pets, e.g. "help me find a lost ginger cat". I can also list everything uploaded at a time, e.g. "show me everything uploaded today".',
    ],
  }
}

// ------------------------------------------------------------------ routes
async function api(method: string, path: string, params: URLSearchParams, body: unknown): Promise<Response> {
  if (method === 'GET' && path === '/me')
    return json({
      sub: USER.sub,
      email: USER.email,
      firstName: USER.given_name,
      lastName: USER.family_name,
      emailVerified: true,
    })

  if (method === 'POST' && path === '/uploads') {
    const b = body as { sha256: string; visibility?: 'public' | 'private' }
    const existing = items.get(b.sha256)
    if (existing) {
      const mine = existing.visibility === 'public' || existing.owner === USER.sub
      return json(
        {
          duplicate: true,
          message: 'This file has already been uploaded.',
          ...(mine ? { fileUrl: fileUrl(b.sha256), thumbnailUrl: thumbUrl(b.sha256) } : {}),
        },
        409,
      )
    }
    items.set(b.sha256, {
      sha256: b.sha256,
      fileType: 'image',
      tags: {},
      animals: [],
      status: 'PENDING',
      createdAt: new Date().toISOString(),
      visibility: b.visibility ?? 'public',
      owner: USER.sub,
      photo: '',
      thumb: '',
    })
    return json(
      {
        duplicate: false,
        uploadUrl: `${UPLOAD_HOST}/${b.sha256}`,
        method: 'PUT',
        headers: {},
        key: `images/${b.sha256}.jpg`,
        fileUrl: fileUrl(b.sha256),
        expiresIn: 900,
      },
      201,
    )
  }
  const status = /^\/uploads\/([0-9a-f]{64})$/.exec(path)
  if (method === 'GET' && status) {
    const item = items.get(status[1])
    if (!item || item.owner !== USER.sub) return json({ message: 'No upload with this hash.' }, 404)
    return json({
      sha256: item.sha256,
      status: item.status,
      tags: item.tags,
      ...(item.note ? { message: item.note } : {}),
    })
  }

  if (method === 'POST' && path === '/query/tags') {
    const query = normaliseQuery(body)
    if (typeof query === 'string') return json({ message: query }, 400)
    const files = withTags(query).map(describe)
    return json({ query, count: files.length, files })
  }
  if (method === 'GET' && path === '/query/species') {
    const names = params
      .getAll('name')
      .flatMap(n => n.split(','))
      .map(n => n.trim())
      .filter(Boolean)
    const files = withTags(Object.fromEntries(names.map(n => [n.toLowerCase(), 1]))).map(describe)
    return json({ species: names, count: files.length, files })
  }
  if (method === 'GET' && path === '/query/thumbnail') {
    const url = params.get('url') ?? ''
    const sha = /\/thumbnails\/([0-9a-f]{64})\.jpg/.exec(url)?.[1]
    if (!sha) return json({ message: 'url must be a thumbnail URL from this application.' }, 400)
    const item = items.get(sha)
    if (!item || !canView(item)) return json({ message: 'No file has this thumbnail.' }, 404)
    return json({
      thumbnailUrl: thumbUrl(sha),
      fileUrl: fileUrl(sha),
      fileSignedUrl: item.photo,
      fileType: item.fileType,
    })
  }
  if (method === 'GET' && path === '/query/link') {
    const item = items.get(params.get('sha') ?? '')
    if (!item || !canView(item)) return json({ message: 'No such file.' }, 404)
    return json({
      url: params.get('kind') === 'thumbnail' ? item.thumb : item.photo,
      expiresIn: 60,
      fileType: item.fileType,
    })
  }
  if (method === 'POST' && path === '/query/lost-pet') {
    const b = body as { species?: string; colour?: string; breed?: string; days?: number; pet?: Animal }
    const days = b.days ?? 30
    if (!Number.isInteger(days) || days < 1 || days > 365)
      return json({ message: '"days" must be a whole number from 1 to 365.' }, 400)
    if (!b.pet && !b.species && !b.colour && !b.breed)
      return json({ message: 'Describe the pet (species, colour or breed) or send its photo.' }, 400)
    const matches = findLostPets(b.species?.toLowerCase() || null, b.colour, b.breed, b.pet ?? null, days)
    return json({
      query: { species: b.species, colour: b.colour, breed: b.breed, days, byImage: Boolean(b.pet) },
      count: matches.length,
      matches,
    })
  }

  if (method === 'POST' && path === '/tags') {
    const b = body as { url?: string[]; urls?: string[]; tags: string[]; operation: 0 | 1 }
    const results = {
      updated: [] as unknown[],
      notFound: [] as string[],
      forbidden: [] as string[],
      invalid: [] as string[],
      conflict: [] as string[],
    }
    const changes = (b.tags ?? []).map(t => {
      const [name, n] = String(t).split(',')
      return [name.trim().toLowerCase(), n ? Number(n) : null] as const
    })
    for (const url of b.url ?? b.urls ?? []) {
      const sha = shaFromUrl(url),
        item = sha ? items.get(sha) : undefined
      if (!sha) {
        results.invalid.push(url)
        continue
      }
      if (!item) {
        results.notFound.push(url)
        continue
      }
      if (item.owner !== USER.sub) {
        results.forbidden.push(url)
        continue
      }
      const tags = { ...item.tags }
      for (const [tag, n] of changes) {
        if (b.operation === 1) tags[tag] = Math.min((tags[tag] ?? 0) + (n ?? 1), 9999)
        else if (tag in tags) {
          tags[tag] = n === null ? 0 : tags[tag] - n
          if (tags[tag] <= 0) delete tags[tag]
        }
      }
      item.tags = tags
      results.updated.push({ url, tags })
    }
    return json(results)
  }
  if (method === 'POST' && path === '/files/delete') {
    const b = body as { urls?: string[]; url?: string[] }
    const results = {
      deleted: [] as unknown[],
      notFound: [] as string[],
      forbidden: [] as string[],
      invalid: [] as string[],
    }
    for (const url of b.urls ?? b.url ?? []) {
      const sha = shaFromUrl(url),
        item = sha ? items.get(sha) : undefined
      if (!sha) results.invalid.push(url)
      else if (!item) results.notFound.push(url)
      else if (item.owner !== USER.sub) results.forbidden.push(url)
      else {
        items.delete(sha)
        results.deleted.push({ url, objects: [`images/${sha}.jpg`, `thumbnails/${sha}.jpg`] })
      }
    }
    return json(results)
  }

  if (method === 'POST' && path === '/chat')
    return json({ ...chat(String((body as { message?: string }).message ?? '')), state: 'Fulfilled' })
  if (method === 'GET' && path === '/subscriptions') return json({ email: USER.email, ...subscription })
  if (method === 'POST' && path === '/subscriptions') {
    const species = ((body as { species?: string[] }).species ?? []).map(s => s.trim().toLowerCase()).filter(Boolean)
    subscription = species.length ? { species, status: 'confirmed' } : { species: [], status: 'none' }
    return json({
      email: USER.email,
      ...subscription,
      message: species.length
        ? `Demo mode: subscribed to ${species.join(', ')}. No e-mail is sent; in the real system SNS asks you to confirm first.`
        : 'Unsubscribed.',
    })
  }
  return json({ message: 'Unknown route.' }, 404)
}

async function search(path: string, form: FormData): Promise<Response> {
  const file = form.get('file')
  if (!(file instanceof Blob)) return json({ message: 'Send the file as multipart form field "file".' }, 400)
  const sha = await sha256Of(file)
  const known = fixtures.find(f => f.sha256 === sha) ?? null
  if (path === '/search/by-file') {
    if (!known)
      return json({
        fileType: 'image',
        framesChecked: 1,
        detectedTags: {},
        count: 0,
        files: [],
        message:
          'Demo mode: the detector does not run in the browser, so only the sample photos have results. Try one of them.',
      })
    const species = Object.keys(known.tags)
    const files = species.length ? withTags(Object.fromEntries(species.map(s => [s, 1]))).map(describe) : []
    return json({
      fileType: 'image',
      framesChecked: 1,
      detectedTags: known.tags,
      query: Object.fromEntries(species.map(s => [s, 1])),
      count: files.length,
      files,
    })
  }
  if (path === '/search/lost-pet') {
    if (!known)
      return json(
        {
          message:
            'Demo mode: photo matching works with the sample photos, because the detector does not run in the browser.',
        },
        422,
      )
    const pets = known.animals.filter(a => a.embedding)
    if (!pets.length) return json({ message: 'No cat or dog was recognised in the photo.' }, 422)
    const pet = pets.reduce((a, b) => ((b.score ?? 0) > (a.score ?? 0) ? b : a))
    const matches = findLostPets(null, null, null, pet, Number(form.get('days') ?? 30))
    return json({
      pet: { species: pet.species, colour: pet.colour, breed: pet.breed, bbox: pet.bbox },
      days: Number(form.get('days') ?? 30),
      count: matches.length,
      matches,
    })
  }
  return json({ message: 'Unknown route.' }, 404)
}

async function upload(sha: string, body: BodyInit | null | undefined): Promise<Response> {
  const item = items.get(sha)
  if (!item || !(body instanceof Blob)) return new Response(null, { status: 403 })
  const known = fixtures.find(f => f.sha256 === sha)
  item.photo = item.thumb = URL.createObjectURL(body)
  // Background processing, as on AWS: the status endpoint reports READY a moment later.
  setTimeout(() => {
    item.status = 'READY'
    if (known) {
      item.tags = known.tags
      item.animals = known.animals
    } else
      item.note =
        "Upload complete. Demo mode: the detector does not run in the browser, so a new photo gets no tags here. The sample photos carry the real detector's output."
  }, 1500)
  return new Response(null, { status: 200 })
}

function cognito(target: string): Response {
  const op = target.split('.').pop()
  if (op === 'GetUser')
    return json({
      Username: USER.sub,
      UserAttributes: [
        { Name: 'email', Value: USER.email },
        { Name: 'email_verified', Value: 'true' },
        { Name: 'given_name', Value: USER.given_name },
        { Name: 'family_name', Value: USER.family_name },
        { Name: 'sub', Value: USER.sub },
      ],
    })
  if (op === 'GlobalSignOut' || op === 'RevokeToken') return json({})
  if (op === 'InitiateAuth')
    return json({
      AuthenticationResult: {
        AccessToken: token('access'),
        IdToken: token('id'),
        ExpiresIn: 3600,
        TokenType: 'Bearer',
      },
    })
  return new Response(
    JSON.stringify({
      __type: 'NotAuthorizedException',
      message: 'Demo mode: there are no real accounts. Use "Enter the demo".',
    }),
    { status: 400, headers: { 'Content-Type': 'application/x-amz-json-1.1' } },
  )
}

// ------------------------------------------------------------------ session and installation
const CLIENT = 'demo-client'
const b64 = (o: unknown) => btoa(JSON.stringify(o)).replace(/=+$/, '').replace(/\+/g, '-').replace(/\//g, '_')
function token(use: 'id' | 'access') {
  const exp = Math.floor(Date.now() / 1000) + 12 * 3600
  const claims = {
    sub: USER.sub,
    iss: 'https://cognito-idp.ap-southeast-2.amazonaws.com/ap-southeast-2_demo',
    exp,
    iat: exp - 3600,
    client_id: CLIENT,
    token_use: use,
    username: USER.sub,
    ...(use === 'id' ? { email: USER.email, email_verified: true, aud: CLIENT } : {}),
  }
  return `${b64({ alg: 'none', typ: 'JWT' })}.${b64(claims)}.demo`
}
export function enterDemo() {
  const prefix = `CognitoIdentityServiceProvider.${CLIENT}`
  try {
    sessionStorage.removeItem('ecoguard-demo-signed-out')
    localStorage.setItem(`${prefix}.LastAuthUser`, USER.sub)
    localStorage.setItem(`${prefix}.${USER.sub}.accessToken`, token('access'))
    localStorage.setItem(`${prefix}.${USER.sub}.idToken`, token('id'))
    localStorage.setItem(`${prefix}.${USER.sub}.refreshToken`, 'demo-refresh')
    localStorage.setItem(`${prefix}.${USER.sub}.clockDrift`, '0')
  } catch {
    /* storage blocked: the visitor stays on the sign-in page */
  }
}

export function installDemoBackend() {
  realFetch = window.fetch.bind(window)
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = input instanceof Request ? input : null
    const url = new URL(request ? request.url : String(input), window.location.href)
    const method = (init?.method ?? request?.method ?? 'GET').toUpperCase()
    if (url.hostname === 'cognito-idp.ap-southeast-2.amazonaws.com') {
      const headers = new Headers(init?.headers ?? request?.headers)
      return cognito(headers.get('x-amz-target') ?? '')
    }
    const isApi = url.href.startsWith(DEMO_API),
      isSearch = url.href.startsWith(DEMO_SEARCH),
      isUpload = url.href.startsWith(UPLOAD_HOST)
    if (!isApi && !isSearch && !isUpload) return realFetch(input, init)
    await ready()
    await wait(250 + Math.random() * 350)
    if (isUpload) return upload(url.pathname.slice(1), init?.body)
    if (isSearch) {
      if (url.pathname === '/whoami')
        return json({
          cloud: 'gcp',
          sub: USER.sub,
          email: USER.email,
          firstName: USER.given_name,
          lastName: USER.family_name,
        })
      return search(url.pathname, init?.body instanceof FormData ? init.body : new FormData())
    }
    let body: unknown = null
    if (typeof init?.body === 'string') {
      try {
        body = JSON.parse(init.body)
      } catch {
        body = null
      }
    }
    return api(method, url.pathname.replace(/^\/dev/, ''), url.searchParams, body)
  }
  try {
    if (!sessionStorage.getItem('ecoguard-demo-signed-out')) enterDemo()
  } catch {
    enterDemo()
  }
}

export function markSignedOut() {
  try {
    sessionStorage.setItem('ecoguard-demo-signed-out', '1')
  } catch {
    /* nothing to remember */
  }
}
