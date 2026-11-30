import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { FormEvent, MouseEvent, ReactNode } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { DemoSamples } from './demo/ui'
import {
  awsGet,
  awsPost,
  errorMessage,
  gcpFileSearch,
  openOriginal,
  uploadMedia,
  waitForProcessing,
  type FileSearch,
  type MediaFile,
  type LostPetMatch,
  type LostPetSearch,
} from './api'

function Intro({ eyebrow, title, children }: { eyebrow: string; title: string; children: ReactNode }) {
  return (
    <div className="page-intro">
      <div className="eyebrow">{eyebrow}</div>
      <h1>{title}</h1>
      <p className="lead">{children}</p>
    </div>
  )
}
function Notice({ text, error = false }: { text: string; error?: boolean }) {
  return text ? (
    <p role={error ? 'alert' : 'status'} className={error ? 'error' : 'success'}>
      {text}
    </p>
  ) : null
}
function Working({ busy, text }: { busy: boolean; text: string }) {
  return busy ? (
    <p role="status" className="notice">
      {text}
    </p>
  ) : null
}

export function UploadPage() {
  const [file, setFile] = useState<File | null>(null)
  const [visibility, setVisibility] = useState<'public' | 'private'>('public')
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [uploaded, setUploaded] = useState<{ duplicate: boolean; fileUrl?: string; thumbnailUrl?: string } | null>(null)
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!file) return
    setBusy(true)
    setError('')
    setStatus('')
    setUploaded(null)
    try {
      const result = await uploadMedia(file, visibility, setStatus)
      setUploaded(result)
      if (result.duplicate) {
        setStatus('Duplicate detected. The existing file was not uploaded again.')
      } else {
        setStatus('Upload complete. Checking the file…')
        // The server validates the file after it arrives: wait briefly so a rejected file is reported here.
        const isVideo = /\.(mp4|mov|avi)$/i.test(file.name)
        const final = result.sha256 ? await waitForProcessing(result.sha256, isVideo ? 20 : 40) : null
        if (final?.status === 'INVALID') {
          setUploaded(null)
          setStatus('')
          setError(final.message || 'The file was rejected: it is not valid media.')
        } else if (final?.status === 'READY' && final.message) {
          setStatus(final.message)
        } else if (final?.status === 'READY') {
          const found = Object.entries(final.tags || {})
            .map(([tag, count]) => `${tag} × ${count}`)
            .join(', ')
          setStatus(
            `Upload complete and processed. ${found ? `Detected: ${found}.` : 'No target species were detected.'}`,
          )
        } else {
          setStatus('Upload complete. Background processing and thumbnails may take a moment.')
        }
      }
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Intro eyebrow="SECURE MEDIA" title="Upload wildlife media">
        Upload JPEG, PNG, WebP, BMP images or MP4, MOV, AVI videos. Files are hashed locally and sent to S3 through a
        time-limited signed URL.
      </Intro>
      <section className="panel wide-panel">
        <form className="stack" onSubmit={submit}>
          <label>
            Select image or video
            <input
              type="file"
              accept=".jpg,.jpeg,.png,.webp,.bmp,.mp4,.mov,.avi,image/jpeg,image/png,image/webp,image/bmp,video/mp4,video/quicktime,video/x-msvideo"
              required
              onChange={event => {
                setFile(event.target.files?.[0] ?? null)
                setUploaded(null)
                setStatus('')
                setError('')
              }}
            />
          </label>
          <DemoSamples
            onPick={picked => {
              setFile(picked)
              setUploaded(null)
              setStatus('')
              setError('')
            }}
          />
          {file && (
            <div className="notice">
              {file.name} · {(file.size / 1024 / 1024).toFixed(2)} MB
            </div>
          )}
          <label>
            Visibility
            <select value={visibility} onChange={e => setVisibility(e.target.value as 'public' | 'private')}>
              <option value="public">Public sighting (searchable in lost-pet search)</option>
              <option value="private">Private file (not included in public lost-pet search)</option>
            </select>
          </label>
          <button disabled={busy || !file} type="submit">
            {busy ? 'Uploading…' : 'Upload securely'}
          </button>
        </form>
        <Notice text={error} error />
        {status &&
          (uploaded ? (
            <p role="status" className={`upload-result ${uploaded.duplicate ? 'duplicate' : 'complete'}`}>
              <span className="upload-result-icon" aria-hidden="true">
                {uploaded.duplicate ? '×' : '✓'}
              </span>
              {status}
            </p>
          ) : (
            <Notice text={status} />
          ))}
        {uploaded?.fileUrl && (
          <>
            <p className="small">
              File reference: <code className="wrap-code">{uploaded.fileUrl}</code>
            </p>
            <div className="action-row">
              <Link className="button" to="/manage" state={{ fileUrl: uploaded.fileUrl }}>
                Manage this upload (tags / delete)
              </Link>
            </div>
          </>
        )}
        {uploaded && (
          <p className="small">
            To see tags and thumbnails after processing, <Link to="/search">run a tag search</Link>. If automatic
            tagging is unavailable, you can manually tag your own upload using the link above. The S3 bucket is private;
            original file URLs are not public download links.
          </p>
        )}
      </section>
    </>
  )
}

/** Owner-only file editing also works when automatic ML tagging is unavailable.
 * Only canonical file references are supplied. Lambda performs the ownership check.
 */
export function ManageMyUploadPage() {
  const location = useLocation()
  const linked = location.state as { fileUrl?: string } | null
  const [fileUrl, setFileUrl] = useState(linked?.fileUrl || '')
  const [tags, setTags] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  const validatedUrl = () => {
    const value = fileUrl.trim()
    let parsed: URL
    try {
      parsed = new URL(value)
    } catch {
      throw new Error('Paste the canonical S3 file reference shown after uploading.')
    }
    if (
      parsed.protocol !== 'https:' ||
      !/^\/(images|videos)\/[a-f0-9]{64}\.[a-z0-9]+$/.test(parsed.pathname) ||
      !parsed.hostname.endsWith('.amazonaws.com') ||
      parsed.search
    ) {
      throw new Error('Use your original image/video file reference, not a signed download or thumbnail URL.')
    }
    return value
  }
  const update = async (operation: 0 | 1) => {
    setMessage('')
    setError('')
    const changes = tags
      .split(/[;\n]+/)
      .map(x => x.trim())
      .filter(Boolean)
    if (!changes.length) {
      setError('Enter a tag such as cat or fox,2.')
      return
    }
    setBusy(true)
    try {
      const url = validatedUrl()
      const result = await awsPost<{
        updated: unknown[]
        forbidden: unknown[]
        notFound: unknown[]
        invalid: unknown[]
        conflict: unknown[]
      }>('/tags', {
        url: [url],
        tags: changes,
        operation,
      })
      if (result.updated.length)
        setMessage(
          `Tag ${operation === 1 ? 'addition' : 'removal'} succeeded. ${result.updated.length} file updated. You can now search using its tags.`,
        )
      else if (result.forbidden.length)
        setError('Ownership check correctly denied this change. Only the original uploader can edit this file.')
      else
        setError(
          `No file updated (${result.notFound.length} missing, ${result.invalid.length} invalid, ${result.conflict.length} conflicts).`,
        )
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  const remove = async () => {
    setMessage('')
    setError('')
    let url: string
    try {
      url = validatedUrl()
    } catch (err) {
      setError(errorMessage(err))
      return
    }
    if (!window.confirm('Permanently delete this upload and its thumbnails? This cannot be undone.')) return
    setBusy(true)
    try {
      const result = await awsPost<{
        deleted: unknown[]
        forbidden: unknown[]
        notFound: unknown[]
        invalid: unknown[]
      }>('/files/delete', { urls: [url] })
      if (result.deleted.length) {
        setMessage('Your file and its indexed records were deleted.')
        setFileUrl('')
        setTags('')
      } else if (result.forbidden.length)
        setError('Ownership check correctly denied deletion: this file belongs to another user.')
      else setError(`Nothing deleted (${result.notFound.length} missing, ${result.invalid.length} invalid).`)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Intro eyebrow="OWNER-ONLY FILE MANAGEMENT" title="Manage my uploads">
        Add or remove tags and delete your own uploads, even before the detector has indexed them. AWS validates file
        ownership on every request.
      </Intro>
      <section className="panel wide-panel">
        <div className="notice">
          Use the <strong>File reference</strong> from your successful upload, or return to{' '}
          <Link to="/upload">Upload</Link>, select your original file and trigger duplicate detection to retrieve its
          reference. A temporary signed download URL will not work here.
        </div>
        <div className="stack">
          <label>
            Canonical file reference
            <input
              type="url"
              value={fileUrl}
              onChange={e => setFileUrl(e.target.value)}
              placeholder="https://bucket.s3.ap-southeast-2.amazonaws.com/images/…"
            />
          </label>
          <label>
            Tags to add or remove, one per line
            <textarea rows={3} value={tags} onChange={e => setTags(e.target.value)} placeholder={'fox\nrabbit,2'} />
          </label>
          <div className="action-row">
            <button disabled={busy || !fileUrl || !tags.trim()} onClick={() => void update(1)}>
              Add tags
            </button>
            <button
              className="button-secondary"
              disabled={busy || !fileUrl || !tags.trim()}
              onClick={() => void update(0)}
            >
              Remove tags
            </button>
            <button className="button-danger" disabled={busy || !fileUrl} onClick={() => void remove()}>
              Delete my file
            </button>
          </div>
        </div>
        <Notice text={error} error />
        <Notice text={message} />
        <p className="small">
          Bulk editing multiple files remains available on the <Link to="/search">Search</Link> page. Manual tags are
          not proof of automatic ML detection.
        </p>
      </section>
    </>
  )
}

/** Opens the full-size original through a fresh 60-second link requested at click time. A link that was
 * copied out of the page earlier is already dead, and the request itself needs a signed-in session. */
function OriginalLink({
  sha256,
  className,
  title,
  ariaLabel,
  children,
}: {
  sha256: string
  className?: string
  title?: string
  ariaLabel?: string
  children: ReactNode
}) {
  const [failed, setFailed] = useState(false)
  const open = async (event: MouseEvent) => {
    event.preventDefault()
    setFailed(false)
    try {
      await openOriginal(sha256)
    } catch {
      setFailed(true)
    }
  }
  return (
    <>
      <a
        href="#open-original"
        className={className}
        title={title}
        aria-label={ariaLabel}
        onClick={event => void open(event)}
      >
        {children}
      </a>
      {failed && (
        <span role="alert" className="muted">
          {' '}
          Could not open the file. Please try again.
        </span>
      )}
    </>
  )
}

function Preview({ file }: { file: MediaFile }) {
  const signed =
    file.previewUrl || (file.fileType === 'video' ? file.fileSignedUrl : file.thumbnailSignedUrl) || file.fileSignedUrl
  if (!signed) return <div className="preview-fallback">Preview processing or unavailable</div>
  if (file.fileType === 'video')
    return (
      <video className="media-preview" controls preload="metadata" src={signed}>
        Your browser cannot play this video.
      </video>
    )
  const tags = Object.entries(file.tags || {})
    .map(([tag, count]) => `${tag} × ${count}`)
    .join(', ')
  const image = (
    <img
      className="media-preview"
      loading="lazy"
      src={signed}
      alt={`${tags || 'Untagged image'} (thumbnail)`}
      referrerPolicy="no-referrer"
    />
  )
  // Clicking the thumbnail opens the full-size original (a temporary signed link) in a new tab.
  return file.fileSignedUrl ? (
    <OriginalLink
      sha256={file.sha256}
      className="preview-link"
      title="Open the full-size original"
      ariaLabel={`Open the full-size original: ${tags || 'untagged image'}`}
    >
      {image}
    </OriginalLink>
  ) : (
    image
  )
}

function MediaCard({
  file,
  selected,
  onSelect,
}: {
  file: MediaFile
  selected?: boolean
  onSelect?: (url: string, checked: boolean) => void
}) {
  const [copied, setCopied] = useState(false)
  const copyThumbnail = async () => {
    if (!file.thumbnailUrl) return
    try {
      await navigator.clipboard.writeText(file.thumbnailUrl)
      setCopied(true)
    } catch {
      setCopied(false)
      window.prompt('Copy this canonical thumbnail URL:', file.thumbnailUrl)
    }
  }
  return (
    <article className="media-card">
      <Preview file={file} />
      <div className="media-body">
        <div className="row-between">
          <strong>{file.fileType === 'video' ? 'Video' : 'Image'}</strong>
          {file.fileUrl && onSelect && (
            <label className="select-inline">
              <input
                type="checkbox"
                checked={Boolean(selected)}
                onChange={e => onSelect(file.fileUrl!, e.target.checked)}
              />{' '}
              Select
            </label>
          )}
        </div>
        <div className="tag-list">
          {Object.entries(file.tags || {}).map(([tag, count]) => (
            <span className="tag" key={tag}>
              {tag} × {count}
            </span>
          ))}
          {!Object.keys(file.tags || {}).length && <span className="muted">No tags yet</span>}
        </div>
        {file.score !== undefined && <p className="small">Match: {Math.round(Number(file.score) * 100)}%</p>}
        {file.createdAt && <p className="small">Added: {new Date(file.createdAt).toLocaleString()}</p>}
        {file.fileSignedUrl && <OriginalLink sha256={file.sha256}>Open original</OriginalLink>}
        {file.thumbnailUrl && (
          <button type="button" className="text-action" onClick={() => void copyThumbnail()}>
            {copied ? 'Thumbnail URL copied' : 'Copy thumbnail URL for lookup'}
          </button>
        )}
      </div>
    </article>
  )
}

export function MediaResults({
  files,
  title = 'Matching files',
  editable = false,
  onChanged,
}: {
  files: MediaFile[]
  title?: string
  editable?: boolean
  onChanged?: () => void
}) {
  const [selected, setSelected] = useState<string[]>([])
  const [tags, setTags] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const toggle = (url: string, checked: boolean) =>
    setSelected(prev => (checked ? Array.from(new Set([...prev, url])) : prev.filter(x => x !== url)))
  const edit = async (operation: 0 | 1) => {
    setError('')
    setMessage('')
    const changes = tags
      .split(/[;\n]+/)
      .map(t => t.trim())
      .filter(Boolean)
    if (!selected.length || !changes.length) {
      setError('Select files and enter tags (one per line, e.g. fox,2).')
      return
    }
    setBusy(true)
    try {
      const result = await awsPost<{
        updated: unknown[]
        forbidden: string[]
        notFound: string[]
        invalid: string[]
        conflict: string[]
      }>('/tags', { url: selected, tags: changes, operation })
      setMessage(
        `Updated ${result.updated.length} file(s). ${result.forbidden.length} forbidden, ${result.notFound.length} missing, ${result.conflict.length} conflicts.`,
      )
      onChanged?.()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  const remove = async () => {
    if (
      !selected.length ||
      !window.confirm(`Permanently delete ${selected.length} selected file(s)? Only your own files can be deleted.`)
    )
      return
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const result = await awsPost<{ deleted: unknown[]; forbidden: string[]; notFound: string[] }>('/files/delete', {
        urls: selected,
      })
      setMessage(
        `Deleted ${result.deleted.length} file(s). ${result.forbidden.length} forbidden, ${result.notFound.length} missing.`,
      )
      setSelected([])
      onChanged?.()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="results-section">
      <div className="row-between">
        <h2>{title}</h2>
        <span className="muted">{files.length} files</span>
      </div>
      {editable && files.some(f => f.fileUrl) && (
        <div className="panel manage-panel">
          <h3>Bulk tag management and deletion</h3>
          <p className="small">
            Select files below. Tag examples: <code>fox,2</code> or <code>rabbit</code>, one per line. Only the original
            uploader may edit or delete a file.
          </p>
          <label>
            Tags to add or remove
            <textarea rows={2} value={tags} onChange={e => setTags(e.target.value)} placeholder={'fox,2\nrabbit'} />
          </label>
          <div className="action-row">
            <button disabled={busy || !selected.length} onClick={() => void edit(1)}>
              Add tags ({selected.length})
            </button>
            <button disabled={busy || !selected.length} className="button-secondary" onClick={() => void edit(0)}>
              Remove tags
            </button>
            <button disabled={busy || !selected.length} className="button-danger" onClick={() => void remove()}>
              Delete selected
            </button>
          </div>
          <Notice text={error} error />
          <Notice text={message} />
        </div>
      )}
      {!files.length ? (
        <div className="empty">
          <h3>No matching files</h3>
          <p>Try another search or upload media and allow some time for processing.</p>
        </div>
      ) : (
        <div className="media-grid">
          {files.map((file, i) => (
            <MediaCard
              file={file}
              key={`${file.sha256}-${i}`}
              selected={selected.includes(file.fileUrl || '')}
              onSelect={editable ? toggle : undefined}
            />
          ))}
        </div>
      )}
    </section>
  )
}

type TagFilter = { id: number; name: string; minimum: number }
type SearchTab = 'tags' | 'thumbnail' | 'uploaded-file'

function getSearchTab(search: string): SearchTab {
  const tab = new URLSearchParams(search).get('tab')
  return tab === 'thumbnail' || tab === 'uploaded-file' ? tab : 'tags'
}

export function SearchPage() {
  const location = useLocation()
  const [filters, setFilters] = useState<TagFilter[]>([{ id: 1, name: '', minimum: 1 }])
  const [next, setNext] = useState(2)
  const [files, setFiles] = useState<MediaFile[]>([])
  const [lastQuery, setLastQuery] = useState<Record<string, number> | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [lookupUrl, setLookupUrl] = useState('')
  const [lookup, setLookup] = useState('')
  const [lookupType, setLookupType] = useState('')
  const [uploadFile, setUploadFile] = useState<File | null>(null)
  const [uploadResults, setUploadResults] = useState<FileSearch | null>(null)
  const [activeTab, setActiveTab] = useState<SearchTab>(() => getSearchTab(location.search))
  const navigate = useNavigate()
  const tabsRef = useRef<HTMLDivElement | null>(null)
  const [tabIndicator, setTabIndicator] = useState({ left: 0, width: 0 })
  useEffect(() => {
    setActiveTab(getSearchTab(location.search))
  }, [location.search])
  useLayoutEffect(() => {
    const tabs = tabsRef.current
    const activeButton = tabs?.querySelector<HTMLButtonElement>('button[aria-selected="true"]')
    if (!tabs || !activeButton) return
    setTabIndicator({ left: activeButton.offsetLeft, width: activeButton.offsetWidth })
  }, [activeTab])
  const selectTab = (tab: SearchTab) => {
    setActiveTab(tab)
    setError('')
    navigate(`/search?tab=${tab}`, { replace: true })
  }
  const search = async (event?: FormEvent) => {
    event?.preventDefault()
    setError('')
    setBusy(true)
    const query: Record<string, number> = {}
    for (const { name, minimum } of filters) {
      const key = name.trim().toLowerCase()
      if (key) query[key] = Math.max(1, Math.trunc(minimum) || 1)
    }
    if (!Object.keys(query).length) {
      setError('Enter at least one animal/species tag.')
      setBusy(false)
      return
    }
    try {
      const found = await awsPost<FileSearch>('/query/tags', query)
      setFiles(found.files || [])
      setLastQuery(query)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  const lookupThumbnail = async (event: FormEvent) => {
    event.preventDefault()
    setError('')
    setLookup('')
    setLookupType('')
    setBusy(true)
    try {
      const result = await awsGet<{ fileSignedUrl?: string; fileType?: string }>(
        `/query/thumbnail?url=${encodeURIComponent(lookupUrl.trim())}`,
      )
      if (!result.fileSignedUrl) throw new Error('No original file link returned.')
      setLookup(result.fileSignedUrl)
      setLookupType(result.fileType || 'image')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  const searchByFile = async (event: FormEvent) => {
    event.preventDefault()
    if (!uploadFile) return
    if (uploadFile.size > MAX_QUERY_FILE_BYTES) {
      setError(tooLargeMessage(uploadFile))
      setUploadResults(null)
      return
    }
    setBusy(true)
    setError('')
    setUploadResults(null)
    try {
      setUploadResults((await gcpFileSearch('/search/by-file', uploadFile)) as FileSearch)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Intro eyebrow="WILDLIFE INTELLIGENCE" title="Search wildlife">
        Search saved sightings by species tags, look up an original from its thumbnail URL, or analyse an image/video to
        find matching sightings.
      </Intro>
      <section className="search-workspace">
        <div ref={tabsRef} className="search-tabs" role="tablist" aria-label="Search methods">
          <span
            className="search-tab-indicator"
            aria-hidden="true"
            style={{ transform: `translateX(${tabIndicator.left}px)`, width: `${tabIndicator.width}px` }}
          />
          <button
            id="search-tab-tags"
            type="button"
            role="tab"
            aria-selected={activeTab === 'tags'}
            aria-controls="search-panel-tags"
            className={activeTab === 'tags' ? 'active' : ''}
            onClick={() => selectTab('tags')}
          >
            Tags
          </button>
          <button
            id="search-tab-thumbnail"
            type="button"
            role="tab"
            aria-selected={activeTab === 'thumbnail'}
            aria-controls="search-panel-thumbnail"
            className={activeTab === 'thumbnail' ? 'active' : ''}
            onClick={() => selectTab('thumbnail')}
          >
            Thumbnail URL
          </button>
          <button
            id="search-tab-uploaded-file"
            type="button"
            role="tab"
            aria-selected={activeTab === 'uploaded-file'}
            aria-controls="search-panel-uploaded-file"
            className={activeTab === 'uploaded-file' ? 'active' : ''}
            onClick={() => selectTab('uploaded-file')}
          >
            Uploaded file
          </button>
        </div>
        <section
          id="search-panel-tags"
          hidden={activeTab !== 'tags'}
          className={`panel wide-panel search-tab-panel ${activeTab === 'tags' ? 'active' : ''}`}
          role="tabpanel"
          aria-labelledby="search-tab-tags"
        >
          <h2>Search by tags</h2>
          <p>
            Find files matching every species/tag condition and minimum count. Only files you are allowed to view are
            returned.
          </p>
          <form className="stack" onSubmit={e => void search(e)}>
            {filters.map((f, i) => (
              <div className="filter-row" key={f.id}>
                <label>
                  Species/tag {i + 1}
                  <input
                    required
                    value={f.name}
                    placeholder="e.g. fox"
                    onChange={e =>
                      setFilters(old => old.map(x => (x.id === f.id ? { ...x, name: e.target.value } : x)))
                    }
                  />
                </label>
                <label>
                  Minimum count
                  <input
                    type="number"
                    min={1}
                    max={9999}
                    required
                    value={f.minimum}
                    onChange={e =>
                      setFilters(old => old.map(x => (x.id === f.id ? { ...x, minimum: Number(e.target.value) } : x)))
                    }
                  />
                </label>
                {filters.length > 1 && (
                  <button
                    type="button"
                    className="button-secondary align-end"
                    onClick={() => setFilters(old => old.filter(x => x.id !== f.id))}
                  >
                    Remove
                  </button>
                )}
              </div>
            ))}
            <div className="action-row">
              <button
                type="button"
                className="button-secondary"
                onClick={() => {
                  setFilters(old => [...old, { id: next, name: '', minimum: 1 }])
                  setNext(n => n + 1)
                }}
              >
                + Add condition
              </button>
              <button disabled={busy} type="submit">
                {busy ? 'Searching…' : 'Search files'}
              </button>
            </div>
          </form>
          <Notice text={error} error />
          <div className="notice search-tip">
            New upload not in the results yet? Tags appear a few moments after processing finishes. You can also{' '}
            <Link to="/manage">add tags to your uploaded file</Link> yourself.
          </div>
        </section>
        <section
          id="search-panel-thumbnail"
          hidden={activeTab !== 'thumbnail'}
          className={`panel wide-panel search-tab-panel ${activeTab === 'thumbnail' ? 'active' : ''}`}
          role="tabpanel"
          aria-labelledby="search-tab-thumbnail"
        >
          <h2>Find original from thumbnail URL</h2>
          <p>Paste an application's canonical thumbnail URL, not a temporary signed preview URL.</p>
          <form className="stack" onSubmit={e => void lookupThumbnail(e)}>
            <label>
              Thumbnail URL
              <input
                type="url"
                required
                value={lookupUrl}
                onChange={e => setLookupUrl(e.target.value)}
                placeholder="https://…/thumbnails/…"
              />
            </label>
            <button disabled={busy}>{busy ? 'Looking up…' : 'Find original'}</button>
          </form>
          <Notice text={error} error />
          {lookup && (
            <>
              <p>
                <a href={lookup} target="_blank" rel="noopener noreferrer">
                  Open original file (temporary link)
                </a>
              </p>
              {lookupType === 'video' ? (
                <video className="media-original" controls preload="metadata" src={lookup}>
                  Your browser cannot play this video.
                </video>
              ) : (
                <a href={lookup} target="_blank" rel="noopener noreferrer">
                  <img
                    className="media-original"
                    src={lookup}
                    alt="Original full-size file"
                    referrerPolicy="no-referrer"
                  />
                </a>
              )}
            </>
          )}
        </section>
        <section
          id="search-panel-uploaded-file"
          hidden={activeTab !== 'uploaded-file'}
          className={`panel wide-panel search-tab-panel ${activeTab === 'uploaded-file' ? 'active' : ''}`}
          role="tabpanel"
          aria-labelledby="search-tab-uploaded-file"
        >
          <h2>Search using an image or video</h2>
          <p>
            GCP analyses this file temporarily, then asks AWS to find saved files containing the detected species. The
            query file is not saved. Up to 30 MB.
          </p>
          <form className="stack" onSubmit={searchByFile}>
            <label>
              Image or video
              <input
                type="file"
                required
                accept=".jpg,.jpeg,.png,.webp,.bmp,.mp4,.mov,.avi"
                onChange={e => {
                  setUploadFile(e.target.files?.[0] ?? null)
                  setUploadResults(null)
                  setError('')
                }}
              />
            </label>
            <DemoSamples
              onPick={picked => {
                setUploadFile(picked)
                setUploadResults(null)
                setError('')
              }}
            />
            {uploadFile && <div className="notice">{uploadFile.name}</div>}
            <button disabled={!uploadFile || busy}>
              {busy ? 'Analysing (may take a while)…' : 'Search by uploaded file'}
            </button>
          </form>
          <Notice text={error} error />
          <Working busy={busy} text="The detector may need time to load its model on first request." />
          {uploadResults && (
            <>
              <div className="panel detection-result">
                <h3>Detection result</h3>
                <p>
                  {uploadResults.message ||
                    `Checked ${uploadResults.framesChecked ?? 1} frame(s). Found ${uploadResults.count} saved file(s).`}
                </p>
                <div className="tag-list">
                  {Object.entries(uploadResults.detectedTags || {}).map(([tag, count]) => (
                    <span className="tag" key={tag}>
                      {tag} × {count}
                    </span>
                  ))}
                </div>
              </div>
              <MediaResults files={uploadResults.files || []} />
            </>
          )}
        </section>
      </section>
      {activeTab === 'tags' && lastQuery && (
        <>
          <div className="action-row results-actions">
            <button
              className="button-secondary"
              onClick={() => navigate('/results', { state: { files, query: lastQuery } })}
            >
              Open results page
            </button>
            <button disabled={busy} onClick={() => void search()}>
              Refresh results
            </button>
          </div>
          <MediaResults files={files} editable onChanged={() => void search()} />
        </>
      )}
    </>
  )
}

export function ResultsPage() {
  const location = useLocation()
  const state = location.state as { files?: MediaFile[]; query?: unknown } | null
  return (
    <>
      <Intro eyebrow="QUERY RESULTS" title="Search results">
        Results are linked to the search you just performed. Re-run a search to refresh temporary signed file links.
      </Intro>
      {state?.files ? (
        <MediaResults files={state.files} editable />
      ) : (
        <div className="empty">
          <h3>No active search</h3>
          <p>
            Your previous result links aren't stored in the browser. <Link to="/search">Run a new search</Link>.
          </p>
        </div>
      )}
    </>
  )
}

// A photo search shows only the closest sightings (the API returns up to 20, best first).
const PHOTO_MATCH_LIMIT = 10

// The search service takes a file of at most 30 MB (Cloud Run refuses anything above 32 MiB before our code sees it,
// and the browser then only reports a network failure), so a larger file is turned away here with the reason.
const MAX_QUERY_FILE_BYTES = 30 * 1024 * 1024
const tooLargeMessage = (file: File) =>
  `This file is ${(file.size / 1048576).toFixed(0)} MB. Search by file accepts up to 30 MB: use a shorter clip or a smaller file.`

export function LostPetPage() {
  const [species, setSpecies] = useState('cat'),
    [colour, setColour] = useState(''),
    [breed, setBreed] = useState(''),
    [days, setDays] = useState(30),
    [photoDays, setPhotoDays] = useState(30)
  const [file, setFile] = useState<File | null>(null),
    [matches, setMatches] = useState<LostPetMatch[] | null>(null)
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [message, setMessage] = useState('')
  const submitText = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError('')
    setMatches(null)
    setMessage('')
    try {
      const result = await awsPost<LostPetSearch>('/query/lost-pet', { species, colour, breed, days })
      setMatches(result.matches || [])
      setMessage(result.message || '')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  const submitPhoto = async (event: FormEvent) => {
    event.preventDefault()
    if (!file) return
    if (file.size > MAX_QUERY_FILE_BYTES) {
      setError(tooLargeMessage(file))
      setMatches(null)
      return
    }
    setBusy(true)
    setError('')
    setMatches(null)
    setMessage('')
    try {
      const result = (await gcpFileSearch('/search/lost-pet', file, { days: String(photoDays) })) as LostPetSearch
      const all = result.matches || []
      setMatches(all.slice(0, PHOTO_MATCH_LIMIT))
      setMessage(
        all.length > PHOTO_MATCH_LIMIT
          ? `Showing the ${PHOTO_MATCH_LIMIT} closest of ${all.length} sightings.`
          : result.message || '',
      )
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Intro eyebrow="LOST PET SEARCH" title="Find matching pet sightings">
        Search recent public sightings of lost cats and dogs by description, or provide a photo of the missing pet.
      </Intro>
      <div className="two-panels">
        <section className="panel">
          <h2>Search by description (AWS)</h2>
          <form className="stack" onSubmit={submitText}>
            <label>
              Species
              <select value={species} onChange={e => setSpecies(e.target.value)}>
                <option value="cat">Cat</option>
                <option value="dog">Dog</option>
              </select>
              <span className="field-hint">
                Pets the model describes: cat, dog. For other species use <Link to="/search">Search</Link>.
              </span>
            </label>
            <label>
              Colour
              <input value={colour} onChange={e => setColour(e.target.value)} placeholder="e.g. ginger" />
            </label>
            <label>
              Breed
              <input value={breed} onChange={e => setBreed(e.target.value)} placeholder="optional" />
            </label>
            <label>
              Look back (days)
              <input type="number" value={days} min={1} max={365} onChange={e => setDays(Number(e.target.value))} />
            </label>
            <button disabled={busy}>Search sightings</button>
          </form>
        </section>
        <section className="panel">
          <h2>Search by photo (GCP)</h2>
          <form className="stack" onSubmit={submitPhoto}>
            <label>
              Photo of missing pet
              <input
                type="file"
                required
                accept=".jpg,.jpeg,.png,.webp,.bmp"
                onChange={e => setFile(e.target.files?.[0] ?? null)}
              />
            </label>
            <DemoSamples only={['cat', 'dog']} onPick={setFile} />
            {file && <div className="notice">{file.name}</div>}
            <label>
              Look back (days)
              <input
                type="number"
                value={photoDays}
                min={1}
                max={365}
                onChange={e => setPhotoDays(Number(e.target.value))}
              />
            </label>
            <p className="small">The file is analysed in memory and is not stored as an upload.</p>
            <button disabled={!file || busy}>Match photo</button>
          </form>
        </section>
      </div>
      <Notice text={error} error />
      <Working busy={busy} text="Searching sightings…" />
      <Notice text={message} />
      {matches && <MediaResults title="Possible matches" files={matches.map(m => ({ ...m.file, score: m.score }))} />}
    </>
  )
}

/** Display only authorized temporary links for returned media, not raw private S3 object URLs. */
function ChatReply({ text, files }: { text: string; files: MediaFile[] }) {
  const pieces: ReactNode[] = []
  const pattern = /https?:\/\/[^\s]+/g
  let last = 0
  let sequence = 0
  for (const match of text.matchAll(pattern)) {
    const index = match.index ?? 0
    pieces.push(text.slice(last, index))
    const candidate = match[0]
    const canonical = candidate.replace(/[),.;]+$/, '')
    const trailing = candidate.slice(canonical.length)
    const media = files.find(file => file.fileUrl === canonical)
    if (media?.fileSignedUrl) {
      pieces.push(
        <OriginalLink key={sequence++} sha256={media.sha256}>
          Open matching {media.fileType === 'video' ? 'video' : 'image'}
        </OriginalLink>,
      )
    } else if (/\.s3[.-][a-z0-9-]+\.amazonaws\.com\//i.test(canonical)) {
      // Canonical S3 URLs are identifiers, NOT downloadable public links.
      pieces.push(
        <span key={sequence++} className="muted">
          (see matching media below)
        </span>,
      )
    } else {
      // Don't turn arbitrary chatbot text into an external clickable link.
      pieces.push(candidate)
    }
    pieces.push(trailing)
    last = index + candidate.length
  }
  pieces.push(text.slice(last))
  return <p>{pieces}</p>
}

type ChatEntry = { from: 'You' | 'EcoGuard'; text: string; files?: MediaFile[] }

export function ChatbotPage() {
  const [input, setInput] = useState(''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  const [history, setHistory] = useState<ChatEntry[]>([]),
    [files, setFiles] = useState<MediaFile[]>([])
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const message = input.trim()
    if (!message) return
    setInput('')
    setError('')
    setBusy(true)
    setHistory(h => [...h, { from: 'You', text: message }])
    try {
      const result = await awsPost<{ messages: string[]; files: MediaFile[]; intent?: string; state?: string }>(
        '/chat',
        { message },
      )
      setHistory(h => [
        ...h,
        {
          from: 'EcoGuard',
          text: (result.messages || []).join('\n') || 'No reply was returned.',
          files: result.files || [],
        },
      ])
      setFiles(result.files || [])
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Intro eyebrow="AWS LEX" title="Wildlife assistant">
        Ask about recent wildlife sightings or lost cats and dogs. The chatbot maintains a Lex session for your
        signed-in account.
      </Intro>
      <section className="panel wide-panel">
        <div className="chat-log" role="log" aria-live="polite">
          {!history.length && (
            <p className="muted">Try “Show photos of foxes from yesterday” or “Help me find a lost ginger cat”.</p>
          )}
          {history.map((entry, i) => (
            <div className={`chat-line ${entry.from === 'You' ? 'chat-own' : ''}`} key={i}>
              <strong>{entry.from}</strong>
              <ChatReply text={entry.text} files={entry.files || []} />
            </div>
          ))}
        </div>
        <form className="action-row" onSubmit={submit}>
          <input
            aria-label="Message to chatbot"
            required
            maxLength={1024}
            value={input}
            onChange={e => setInput(e.target.value)}
            placeholder="Ask about sightings…"
          />
          <button disabled={busy || !input.trim()}>{busy ? 'Sending…' : 'Send'}</button>
        </form>
        <Notice text={error} error />
      </section>
      {files.length > 0 && <MediaResults title="Chatbot matches" files={files} />}
    </>
  )
}

export function SubscriptionsPage() {
  const [species, setSpecies] = useState(''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [message, setMessage] = useState('')
  const load = async () => {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const data = await awsGet<{ species: string[]; status: string }>('/subscriptions')
      setSpecies(data.species.join(', '))
      setMessage(`Subscription status: ${data.status}`)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  const save = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const data = await awsPost<{ message?: string; status: string }>('/subscriptions', {
        species: species
          .split(',')
          .map(s => s.trim())
          .filter(Boolean),
      })
      setMessage(data.message || `Status: ${data.status}`)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Intro eyebrow="EMAIL ALERTS" title="Species notifications">
        Subscribe to email alerts for new wildlife sightings by species. You'll need to confirm the email that SNS sends
        you.
      </Intro>
      <section className="panel wide-panel">
        <div className="action-row">
          <button className="button-secondary" disabled={busy} onClick={() => void load()}>
            Load current subscription
          </button>
        </div>
        <form onSubmit={save} className="stack">
          <label>
            Species (comma-separated)
            <input value={species} onChange={e => setSpecies(e.target.value)} placeholder="fox, cat, cane toad" />
          </label>
          <div className="action-row">
            <button disabled={busy}>Save subscription</button>
            <button
              type="button"
              className="button-secondary"
              disabled={busy}
              onClick={() => {
                setSpecies('')
                setMessage('Clear and click Save to unsubscribe.')
              }}
            >
              Clear all
            </button>
          </div>
        </form>
        <Notice text={error} error />
        <Notice text={message} />
      </section>
    </>
  )
}
